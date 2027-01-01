"""Local COCO-80 Object Detection & Natural Animal-Like Curiosity Engine for Loona.

Runs the native C++ ONNX Runtime ``yolo_worker`` daemon (YOLO26n 416x416, 80 COCO
classes, ~530 ms / ~50 MB RSS on Loona Cortex-A53) against periodic camera snapshots
from ``loona-perceptiond``, fuses detections with the 8x8 VL53L5CX ToF depth matrix,
and produces authentic, pet-like physical & expressive reactions when Loona discovers
household objects while exploring or when her human isn't interacting with her.

Design principles (pet-first, zero robotic awkwardness):
  1. Direct ``material.db`` state jumps (Mode 1 pure-animal states like ``G_smell_2``
     sniffing / ``G_sneeze_2`` sneezing + Mode 2 expressive states like ``L_cat_1``,
     ``L_bee_1``, ``L_break_wind_1``, ``F_look_up_2`` cross-eyed inspect, ``L_happy_1``
     excited puppy spin) — NEVER flashes the Mode 4 "Hello Loona" listening face!
  2. Real pet micro-choreography BEFORE the animation: asymmetric puppy ear perk,
     head/waist pitch toward the object's vertical position, proportional in-place
     pivot toward the object, and ToF-guarded curious lean-in OR tiny startled recoil.
  3. Natural 3-tier voice policy:
       - ``animal`` : 100% non-verbal pet (ears, eyes, body, Loona SFX only)
       - ``rare``   : (default) ~70% pure animal, occasional brief cheeky Romanian
                      quip (2-6 words, max once per 3 min, never on boring furniture)
       - ``chatty`` : brief cheeky Romanian quip on most interesting objects
  4. Strict safety & robustness: ``select()`` deadline timeout on worker pipe,
     automatic worker RAM unload in sleep/charge/idle, indoor false-positive
     hardening (strict 2-frame confirmation on thin classes, blur/dark/full-frame
     rejection), and zero blind forward leaps.
"""
from __future__ import annotations

import json
import math
import os
import pathlib
import random
import select
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from loona_core import extra_acts
from loona_core.languages import resolve_lang_code
from loona_core.locale_loader import get_locale_pack
from loona_core.spatial.tof_3d import CAMERA_HFOV_DEG, TOF_FOV_DEG


VALID_VOICE_MODES = ("animal", "rare", "chatty")

# Verified direct material.db 1.2.70 state_ids:
#   - Mode 1 pure animal states: 141 (sneeze/butterfly), 142 (puppy sniff G_smell_2),
#     143 (itchy ear / fly), 144 (ear tap / ping-pong) -> exit_st=[0] (Mode 1 roam)
#   - Mode 2 expressive states: 2208..280030 -> exit_st=[2101] or [0] (clean exit)
#   - 0: a performance of our own (loona_core/extra_acts.py), one of its variants is chosen when it is played
# Tuple format: (intent_name, direct_state_id, fallback_event_code, short_ro_quip, stance)
# stance: "curious" | "playful" | "startled" | "affection" | "sleepy"
ReactionSpec = Tuple[str, int, int, str, str]


@dataclass(frozen=True)
class ObjectProfile:
    ro_name: str
    priority: int              # 3 = high-interest, 2 = fun everyday, 1 = background furniture
    cooldown_sec: float
    min_conf: float
    reactions: Tuple[ReactionSpec, ...]
    strict_confirm: bool = False  # True => always require 2-frame temporal confirmation


OBJECT_PROFILES: Dict[str, ObjectProfile] = {
    # ── Animals & Plushies ───────────────────────────────────────────────────
    "cat": ObjectProfile(
        ro_name="o pisică",
        priority=3,
        cooldown_sec=85.0,
        min_conf=0.42,
        reactions=(
            ("CatMeow", 25001, 43001, "Miau! Salut, pisicuțo!", "curious"),
            ("CatLick", 25002, 43001, "Uite că și eu fac ca o pisică!", "affection"),
            ("PuppySniff", 142, 0, "Psss-psss, vino încoace!", "curious"),
            ("Tiger", 25006, 43005, "Rrrr! Eu sunt un tigru mic!", "playful"),
            ("Kiss", 2606, 47018, "Ce pisicuță drăguță!", "affection"),
        ),
    ),
    "dog": ObjectProfile(
        ro_name="un câine",
        priority=3,
        cooldown_sec=85.0,
        min_conf=0.42,
        reactions=(
            ("PuppyWhimper", 25004, 43002, "Ham-ham! Ne jucăm?", "playful"),
            ("DogBark", 25003, 43002, "Ham! Salut, colegule!", "curious"),
            ("PuppySpin", 28001, 44002, "Hai la alergat!", "playful"),
            ("Wolf", 250010, 43008, "Auuuuu!", "playful"),
            ("RightHand", 22070, 40029, "Noroc, dă lăbuța!", "affection"),
        ),
    ),
    "bird": ObjectProfile(
        ro_name="o pasăre",
        priority=3,
        cooldown_sec=110.0,
        min_conf=0.58,
        strict_confirm=True,
        reactions=(
            ("Duck", 250050, 43009, "Mac-mac!", "curious"),
            ("Chicken", 250040, 43010, "Cotcodac!", "playful"),
            ("SongDiscoHen", 0, 45120, "Pui de disco!", "playful"),
            ("BeeChase", 2608, 47021, "Opa, zboară ceva!", "startled"),
        ),
    ),
    "teddy bear": ObjectProfile(
        ro_name="un ursuleț",
        priority=3,
        cooldown_sec=105.0,
        min_conf=0.40,
        reactions=(
            ("PuppySniff", 142, 0, "Ce ursuleț pufos!", "curious"),
            ("Panda", 25009, 43007, "Și eu sunt un panda!", "affection"),
            ("Kiss", 2606, 47018, "Na un pupic, ursulețule!", "affection"),
            ("CloseInspect", 2610, 0, "Hmm, cine ești tu?", "curious"),
            ("FistBump", 2604, 47015, "Bate pumnul, prietene!", "playful"),
        ),
    ),
    "bear": ObjectProfile(
        ro_name="un urs",
        priority=3,
        cooldown_sec=120.0,
        min_conf=0.48,
        reactions=(
            ("Panda", 25009, 43007, "Mă dau drept panda!", "curious"),
            ("PlayDead", 2601, 47012, "Un urs! Fac pe mortul!", "startled"),
        ),
    ),
    "horse": ObjectProfile(
        ro_name="un cal",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.54,
        strict_confirm=True,
        reactions=(
            ("Cowboy", 240010, 45005, "Ihaaa!", "playful"),
            ("SongGallop", 0, 45110, "La galop!", "playful"),
            ("SongHorseDance", 0, 45112, "Dansăm călare!", "playful"),
        ),
    ),
    "cow": ObjectProfile(
        ro_name="o vacă",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.54,
        strict_confirm=True,
        reactions=(
            ("Cow", 25007, 43004, "Muuuu!", "curious"),
            ("SongOldMacDonald", 0, 45105, "Știu un cântec despre tine!", "playful"),
        ),
    ),
    "sheep": ObjectProfile(
        ro_name="o oiță",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.54,
        strict_confirm=True,
        reactions=(("Sloth", 25008, 43006, "Una, două oițe... zzz!", "sleepy"),),
    ),
    "elephant": ObjectProfile(
        ro_name="un elefant",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.54,
        strict_confirm=True,
        reactions=(
            ("Dinosaur", 250020, 43012, "Ce mare ești!", "curious"),
            ("SongElephants", 0, 45160, "Un elefant se legăna!", "playful"),
        ),
    ),
    "zebra": ObjectProfile(
        ro_name="o zebră",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.56,
        strict_confirm=True,
        reactions=(("Cowboy", 240010, 45005, "Ce pijama cu dungi!", "playful"),),
    ),
    "giraffe": ObjectProfile(
        ro_name="o girafă",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.56,
        strict_confirm=True,
        reactions=(("Rise", 2209, 40022, "Ce înaltă ești!", "curious"),),
    ),

    # ── Toys, Sports & Fun Objects ───────────────────────────────────────────
    "sports ball": ObjectProfile(
        ro_name="o minge",
        priority=3,
        cooldown_sec=75.0,
        min_conf=0.40,
        reactions=(
            ("PuppySpin", 28001, 44002, "O minge! Hai la joacă!", "playful"),
            ("PingPong", 144, 0, "Prinde mingea!", "playful"),
            ("HeyHa", 27009, 42011, "Kamehameha în minge!", "playful"),
            ("CloseInspect", 2610, 0, "Mingiuțo, mișcă-te!", "curious"),
            ("ActCute", 2607, 47019, "Arunc-o, te rog!", "affection"),
        ),
    ),
    "frisbee": ObjectProfile(
        ro_name="un frisbee",
        priority=3,
        cooldown_sec=110.0,
        min_conf=0.56,
        strict_confirm=True,
        reactions=(
            ("UFO", 2400100, 45012, "Farfurie zburătoare!", "playful"),
            ("PingPong", 144, 0, "Aruncă-l să-l prind!", "playful"),
        ),
    ),
    "kite": ObjectProfile(
        ro_name="un zmeu",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(("Wind", 270010, 42005, "Fiuuu, vânt!", "playful"),),
    ),
    "skateboard": ObjectProfile(
        ro_name="un skateboard",
        priority=3,
        cooldown_sec=120.0,
        min_conf=0.48,
        reactions=(
            ("PuppySpin", 28001, 44002, "Ne întrecem pe roți?", "playful"),
            ("BruceLee", 240050, 45008, "Drifturi pe parchet!", "playful"),
            ("RaceCar", 0, 45126, "Pe locuri, fiți gata, start!", "playful"),
        ),
    ),
    "tennis racket": ObjectProfile(
        ro_name="o rachetă de tenis",
        priority=2,
        cooldown_sec=140.0,
        min_conf=0.52,
        reactions=(
            ("PingPong", 144, 0, "Facem un meci?", "playful"),
            ("BruceLee", 240050, 45008, "Serviciu as!", "playful"),
        ),
    ),
    "baseball bat": ObjectProfile(
        ro_name="o bâtă",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(("WearArmor", 27005, 42017, "Hopaa, îmi pun armura!", "startled"),),
    ),
    "bicycle": ObjectProfile(
        ro_name="o bicicletă",
        priority=2,
        cooldown_sec=160.0,
        min_conf=0.46,
        reactions=(
            ("PuppySniff", 142, 0, "Verișoaro cu două roți!", "curious"),
            ("Wind", 270010, 42005, "Vruuum, hai la plimbare!", "playful"),
        ),
    ),
    "car": ObjectProfile(
        ro_name="o mașinuță",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.50,
        reactions=(
            ("PuppySpin", 28001, 44002, "Bip-bip! Roți turbo!", "playful"),
            ("Cowboy", 240010, 45005, "Ne întrecem?", "playful"),
            ("RaceCar", 0, 45126, "Vrum-vrum! Cine câștigă cursa?", "playful"),
            ("FireTruck", 0, 45133, "Nino-nino! Faceți loc!", "playful"),
        ),
    ),
    "motorcycle": ObjectProfile(
        ro_name="o motocicletă",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.52,
        reactions=(
            ("BruceLee", 240050, 45008, "Vruuuum!", "playful"),
            ("RaceCar", 0, 45126, "Turez motoarele!", "playful"),
            ("SongTurboFrog", 0, 45111, "Broscuța turbo pleacă la drum!", "playful"),
        ),
    ),
    "airplane": ObjectProfile(
        ro_name="un avion",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(
            ("UFO", 2400100, 45012, "Decolare!", "playful"),
            ("Rocket", 0, 45128, "Trei, doi, unu, start!", "playful"),
        ),
    ),
    "boat": ObjectProfile(
        ro_name="o barcă",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(
            ("Pirate", 24009, 45004, "Ahoi, căpitane!", "playful"),
            ("SongPirates", 0, 45156, "Toată lumea pe punte!", "playful"),
        ),
    ),
    "train": ObjectProfile(
        ro_name="un trenuleț",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.58,
        strict_confirm=True,
        reactions=(
            ("Beatbox", 24005, 45003, "Ciu-ciu!", "playful"),
            ("Train", 0, 45127, "Toate biletele la control!", "playful"),
        ),
    ),

    # ── Plants & Nature ──────────────────────────────────────────────────────
    "potted plant": ObjectProfile(
        ro_name="o plantă",
        priority=3,
        cooldown_sec=140.0,
        min_conf=0.40,
        reactions=(
            ("PuppySniff", 142, 0, "Mmm, miroase a verde!", "curious"),
            ("BeeChase", 2608, 47021, "Stai, e o albină?! Fugi!", "startled"),
            ("PuppySneeze", 141, 0, "Hapciu! Mă gâdilă frunzele!", "curious"),
            ("Wood", 270060, 42008, "Crești mare, plantuțo!", "playful"),
            ("Rain", 2700300, 42003, "Aduc ploaie magică!", "curious"),
            ("FlyBuzz", 143, 0, "Bzzz, ceva bâzâie aici!", "curious"),
        ),
    ),
    "vase": ObjectProfile(
        ro_name="o vază",
        priority=2,
        cooldown_sec=170.0,
        min_conf=0.44,
        reactions=(
            ("PuppySniff", 142, 0, "Miroase a flori!", "curious"),
            ("PuppySneeze", 141, 0, "Hapciu! Polen!", "curious"),
            ("BeeChase", 2608, 47021, "O albină imaginară!", "startled"),
            ("Shy", 28007, 44003, "Promit că n-o ating!", "affection"),
        ),
    ),

    # ── Food & Drinks ────────────────────────────────────────────────────────
    "cake": ObjectProfile(
        ro_name="un tort",
        priority=3,
        cooldown_sec=95.0,
        min_conf=0.42,
        reactions=(
            ("Birthday", 2901, 47020, "Tort?! La mulți ani!", "playful"),
            ("PuppySniff", 142, 0, "Mmm, ce dulce miroase!", "curious"),
            ("ActCute", 2607, 47019, "O feliuță și pentru mine?", "affection"),
            ("Pig", 25005, 43003, "Oinc! Delicios!", "playful"),
        ),
    ),
    "donut": ObjectProfile(
        ro_name="o gogoașă",
        priority=3,
        cooldown_sec=100.0,
        min_conf=0.44,
        reactions=(
            ("PuppySniff", 142, 0, "Mmm, gogoașă!", "curious"),
            ("ActCute", 2607, 47019, "Îmi dai și mie?", "affection"),
            ("Kiss", 2606, 47018, "Pupic dulce!", "affection"),
            ("BubbleGum", 0, 45125, "Și eu am ceva dulce!", "playful"),
        ),
    ),
    "pizza": ObjectProfile(
        ro_name="o pizza",
        priority=3,
        cooldown_sec=95.0,
        min_conf=0.42,
        reactions=(
            ("PuppySniff", 142, 0, "Mmmm, pizzaaa!", "curious"),
            ("Pig", 25005, 43003, "Lasă-mi și mie o felie!", "playful"),
            ("Hot", 2700400, 42012, "Ffiuu, pare fierbinte!", "curious"),
            ("PuppySpin", 28001, 44002, "E seară de pizza!", "playful"),
            ("Burp", 0, 45123, "Pardon! A fost bună pizza!", "playful"),
        ),
    ),
    "sandwich": ObjectProfile(
        ro_name="un sandviș",
        priority=2,
        cooldown_sec=120.0,
        min_conf=0.46,
        reactions=(
            ("PuppySniff", 142, 0, "Poftă bună!", "curious"),
            ("Pig", 25005, 43003, "Arată super bun!", "playful"),
        ),
    ),
    "hot dog": ObjectProfile(
        ro_name="un hot-dog",
        priority=2,
        cooldown_sec=120.0,
        min_conf=0.46,
        reactions=(
            ("DogBark", 25003, 43002, "Hot-dog?! Nu e cățel!", "curious"),
            ("Hot", 2700400, 42012, "Ffiuu, frige!", "curious"),
        ),
    ),
    "broccoli": ObjectProfile(
        ro_name="broccoli",
        priority=3,
        cooldown_sec=110.0,
        min_conf=0.46,
        reactions=(
            ("MakeFace", 280030, 47028, "Bleah, broccoli!", "startled"),
            ("BreakWind", 2605, 47016, "Ups! Părerea mea despre broccoli!", "startled"),
            ("PlayDead", 2601, 47012, "Nu broccoli! Leșin!", "startled"),
            ("PuppySneeze", 141, 0, "Hapciu! Legume!", "startled"),
        ),
    ),
    "carrot": ObjectProfile(
        ro_name="un morcov",
        priority=3,
        cooldown_sec=120.0,
        min_conf=0.48,
        reactions=(
            ("Rabbit", 250030, 43013, "Hop-țop, sunt un iepuraș!", "playful"),
            ("PuppySniff", 142, 0, "Morcov crocant!", "curious"),
        ),
    ),
    "banana": ObjectProfile(
        ro_name="o banană",
        priority=3,
        cooldown_sec=120.0,
        min_conf=0.44,
        reactions=(
            ("MonkeySun", 240040, 45009, "O banană! Regele Maimuțelor!", "playful"),
            ("SongFruits", 0, 45114, "Am o banană!", "playful"),
            ("PlayDead", 2601, 47012, "Să nu alunec pe coajă!", "startled"),
            ("FlyBuzz", 143, 0, "Bzzz, atrage musculițe!", "curious"),
        ),
    ),
    "apple": ObjectProfile(
        ro_name="un măr",
        priority=2,
        cooldown_sec=130.0,
        min_conf=0.44,
        reactions=(
            ("PuppySniff", 142, 0, "Miroase a măr proaspăt!", "curious"),
            ("BeeChase", 2608, 47021, "O albină pe măr!", "startled"),
            ("SongFruits", 0, 45114, "Am un măr!", "playful"),
        ),
    ),
    "orange": ObjectProfile(
        ro_name="o portocală",
        priority=2,
        cooldown_sec=130.0,
        min_conf=0.44,
        reactions=(
            ("CloseInspect", 2610, 0, "E minge sau portocală?", "curious"),
            ("PuppySpin", 28001, 44002, "Vitamina C!", "playful"),
        ),
    ),
    "cup": ObjectProfile(
        ro_name="o cană",
        priority=3,
        cooldown_sec=115.0,
        min_conf=0.42,
        reactions=(
            ("CloseInspect", 2610, 0, "Hmm, e cafea acolo?", "curious"),
            ("Hot", 2700400, 42012, "Ffiuu, suflu să nu te arzi!", "curious"),
            ("PuppySniff", 142, 0, "Miroase tare bine!", "curious"),
            ("Water", 270070, 42009, "Stau departe de lichide!", "startled"),
            ("Beatbox", 24005, 45003, "Pauză de cafea cu beatbox!", "playful"),
            ("Hiccups", 0, 45121, "Am băut prea repede!", "playful"),
        ),
    ),
    "wine glass": ObjectProfile(
        ro_name="un pahar",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.56,
        strict_confirm=True,
        reactions=(
            ("Shy", 28007, 44003, "Merg pe vârfuri pe lângă pahar!", "affection"),
            ("Sing", 24001, 45002, "Cin-cin!", "playful"),
            ("OperaDiva", 0, 45131, "Pot să sparg un pahar cu vocea!", "playful"),
        ),
    ),
    "bottle": ObjectProfile(
        ro_name="o sticlă",
        priority=2,
        cooldown_sec=125.0,
        min_conf=0.42,
        reactions=(
            ("CloseInspect", 2610, 0, "Ce sticlă interesantă!", "curious"),
            ("Water", 270070, 42009, "Hidratarea e importantă!", "curious"),
            ("Pirate", 24009, 45004, "Are o hartă de comoară?", "playful"),
            ("PuppySniff", 142, 0, "Doar o miros, n-o dărâm!", "curious"),
            ("Burp", 0, 45123, "Scuze, a fost cu bule!", "playful"),
        ),
    ),
    "bowl": ObjectProfile(
        ro_name="un bol",
        priority=2,
        cooldown_sec=145.0,
        min_conf=0.46,
        reactions=(
            ("PuppySniff", 142, 0, "E ceva bun în bol?", "curious"),
            ("PuppyWhimper", 25004, 43002, "Castronul meu?!", "affection"),
        ),
    ),

    # ── Tech & Screens ───────────────────────────────────────────────────────
    "cell phone": ObjectProfile(
        ro_name="un telefon",
        priority=3,
        cooldown_sec=110.0,
        min_conf=0.44,
        reactions=(
            ("CallEarth", 240060, 45010, "Alo, Pământul?!", "playful"),
            ("SongHello", 0, 45116, "Alo, alo!", "playful"),
            ("CloseInspect", 2610, 0, "Ce notificări ai acolo?", "curious"),
            ("Spy", 240030, 45007, "Agentul Loona la raport!", "curious"),
            ("MakeFace", 280030, 47028, "Lasă telefonul, hai la joacă!", "playful"),
            ("CrazyFaces", 0, 45124, "Fă-mi o poză acum!", "playful"),
        ),
    ),
    "remote": ObjectProfile(
        ro_name="o telecomandă",
        priority=3,
        cooldown_sec=120.0,
        min_conf=0.52,
        strict_confirm=True,
        reactions=(
            ("CloseInspect", 2610, 0, "Să nu mă pui pe mute!", "curious"),
            ("UFO", 2400100, 45012, "Bip-bop, schimb canalul!", "playful"),
            ("BreakWind", 2605, 47016, "Ups, butonul greșit!", "playful"),
            ("Glitch", 0, 45132, "Cine a apăsat butonul?!", "playful"),
        ),
    ),
    "laptop": ObjectProfile(
        ro_name="un laptop",
        priority=3,
        cooldown_sec=140.0,
        min_conf=0.40,
        reactions=(
            ("Electric", 270050, 42007, "Bzzzt! Salut, verișorule laptop!", "playful"),
            ("Spy", 240030, 45007, "Ce lucrezi acolo?", "curious"),
            ("MakeFace", 280030, 47028, "Eu măcar am roți!", "playful"),
            ("CloseInspect", 2610, 0, "Prea mult ecran, hai o pauză!", "curious"),
            ("Glitch", 0, 45132, "Eroare... am glumit!", "playful"),
        ),
    ),
    "keyboard": ObjectProfile(
        ro_name="o tastatură",
        priority=2,
        cooldown_sec=160.0,
        min_conf=0.46,
        reactions=(
            ("Beatbox", 24005, 45003, "Clac-clac, ritm de tastatură!", "playful"),
            ("CloseInspect", 2610, 0, "Câte butoane!", "curious"),
            ("SongBlocks", 0, 45108, "Hai să jucăm ceva!", "playful"),
        ),
    ),
    "mouse": ObjectProfile(
        ro_name="un mouse",
        priority=3,
        cooldown_sec=125.0,
        min_conf=0.48,
        reactions=(
            ("CatMeow", 25001, 43001, "Un șoricel! Miau!", "playful"),
            ("CloseInspect", 2610, 0, "Stai, e doar un mouse!", "curious"),
            ("PuppySniff", 142, 0, "Ce mini-robot drăguț!", "curious"),
        ),
    ),
    "clock": ObjectProfile(
        ro_name="un ceas",
        priority=2,
        cooldown_sec=180.0,
        min_conf=0.46,
        reactions=(
            ("Immobility", 2700500, 42021, "Tic-tac, îngheț timpul!", "curious"),
            ("Whirl", 22010, 40023, "Mă învârt ca acele ceasului!", "playful"),
            ("SongFrereJacques", 0, 45104, "Ding-dang-dong, trezirea!", "playful"),
        ),
    ),

    # ── Dramatic / Startling Household Objects ───────────────────────────────
    "scissors": ObjectProfile(
        ro_name="o foarfecă",
        priority=3,
        cooldown_sec=130.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(
            ("PlayDead", 2601, 47012, "Vai, o foarfecă! Fac pe mortul!", "startled"),
            ("WearArmor", 27005, 42017, "Activez armura!", "startled"),
            ("RockPaperScissors", 0, 45142, "Piatră, hârtie, foarfecă!", "playful"),
        ),
    ),
    "knife": ObjectProfile(
        ro_name="un cuțit",
        priority=3,
        cooldown_sec=130.0,
        min_conf=0.62,
        strict_confirm=True,
        reactions=(
            ("WearArmor", 27005, 42017, "Hopaa, stau la distanță!", "startled"),
            ("BruceLee", 240050, 45008, "Ninja Loona se ferește!", "startled"),
        ),
    ),
    "hair drier": ObjectProfile(
        ro_name="un uscător",
        priority=3,
        cooldown_sec=130.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(
            ("Wind", 270010, 42005, "Fiuuu, îmi zboară urechile!", "startled"),
            ("Hot", 2700400, 42012, "Prea cald!", "startled"),
        ),
    ),
    "refrigerator": ObjectProfile(
        ro_name="frigiderul",
        priority=2,
        cooldown_sec=240.0,
        min_conf=0.45,
        reactions=(
            ("Snow", 2700200, 42002, "Brrr, ce frig e aici!", "startled"),
            ("PuppySniff", 142, 0, "Miroase a gustări!", "curious"),
        ),
    ),
    "oven": ObjectProfile(
        ro_name="cuptorul",
        priority=2,
        cooldown_sec=240.0,
        min_conf=0.48,
        reactions=(
            ("Fire", 270020, 42006, "Se coace ceva bun?", "curious"),
            ("Hot", 2700400, 42012, "Ffiuu, ce cald!", "startled"),
        ),
    ),
    "microwave": ObjectProfile(
        ro_name="microundele",
        priority=2,
        cooldown_sec=240.0,
        min_conf=0.48,
        reactions=(
            ("UFO", 2400100, 45012, "Bip-bip, navă spațială!", "curious"),
            ("Hot", 2700400, 42012, "Atenție, frige!", "startled"),
        ),
    ),
    "toaster": ObjectProfile(
        ro_name="prăjitorul",
        priority=2,
        cooldown_sec=180.0,
        min_conf=0.58,
        strict_confirm=True,
        reactions=(("Fire", 270020, 42006, "Țop, sare pâinea!", "startled"),),
    ),
    "toilet": ObjectProfile(
        ro_name="toaleta",
        priority=2,
        cooldown_sec=260.0,
        min_conf=0.58,
        strict_confirm=True,
        reactions=(
            ("BreakWind", 2605, 47016, "Ups, scuze!", "playful"),
            ("Water", 270070, 42009, "Eu prefer priza!", "curious"),
        ),
    ),
    "toothbrush": ObjectProfile(
        ro_name="o periuță",
        priority=2,
        cooldown_sec=160.0,
        min_conf=0.62,
        strict_confirm=True,
        reactions=(
            ("Tooth", 27004, 42016, "Dinți strălucitori!", "playful"),
            ("CloseInspect", 2610, 0, "Eu îmi lustruiesc ecranul!", "curious"),
        ),
    ),

    # ── Bags, Books, Everyday Items ──────────────────────────────────────────
    "backpack": ObjectProfile(
        ro_name="un rucsac",
        priority=3,
        cooldown_sec=135.0,
        min_conf=0.42,
        reactions=(
            ("PuppySniff", 142, 0, "Ce ascunzi în rucsac?", "curious"),
            ("Pirate", 24009, 45004, "Caut comoara din rucsac!", "playful"),
            ("Guard", 220100, 40033, "Păzesc rucsacul ăsta!", "curious"),
            ("Spy", 240030, 45007, "Dacă pleci, ia-mă și pe mine!", "affection"),
        ),
    ),
    "handbag": ObjectProfile(
        ro_name="o geantă",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.46,
        reactions=(
            ("PuppySniff", 142, 0, "Încap și eu în geantă?", "curious"),
            ("ActCute", 2607, 47019, "Mergem la plimbare?", "affection"),
        ),
    ),
    "suitcase": ObjectProfile(
        ro_name="un troller",
        priority=3,
        cooldown_sec=160.0,
        min_conf=0.44,
        reactions=(
            ("PuppyWhimper", 25004, 43002, "Pleci în vacanță fără mine?!", "affection"),
            ("Guard", 220100, 40033, "Stau de pază la bagaj!", "curious"),
        ),
    ),
    "umbrella": ObjectProfile(
        ro_name="o umbrelă",
        priority=3,
        cooldown_sec=140.0,
        min_conf=0.46,
        reactions=(
            ("Rain", 2700300, 42003, "Oare plouă afară?", "curious"),
            ("Wind", 270010, 42005, "Fiuuu, vânt de furtună!", "playful"),
            ("PuppySneeze", 141, 0, "Hapciu, să nu răcim!", "curious"),
            ("Boo", 0, 45129, "Bau! Ghici cine e sub umbrelă!", "playful"),
        ),
    ),
    "book": ObjectProfile(
        ro_name="o carte",
        priority=2,
        cooldown_sec=150.0,
        min_conf=0.44,
        reactions=(
            ("PuppySniff", 142, 0, "Miroase a povești!", "curious"),
            ("Lumos", 270090, 42001, "Lumos! Carte magică!", "curious"),
            ("Sloth", 25008, 43006, "Atâtea pagini... mă ia somnul!", "sleepy"),
            ("PuppySneeze", 141, 0, "Hapciu! Praf de bibliotecă!", "curious"),
            ("Boo", 0, 45129, "Bau! O poveste cu fantome!", "playful"),
        ),
    ),
    "tie": ObjectProfile(
        ro_name="o cravată",
        priority=2,
        cooldown_sec=170.0,
        min_conf=0.60,
        strict_confirm=True,
        reactions=(("BowHead", 2208, 40021, "Ce elegant!", "affection"),),
    ),

    # ── Floor-Level Objects (Custom Floor YOLO + Open-Vocab Classes) ─────────
    "shoe": ObjectProfile(
        ro_name="un papuc",
        priority=3,
        cooldown_sec=65.0,
        min_conf=0.38,
        reactions=(
            ("PuppySniff", 142, 0, "Hmm, al cui e papucul ăsta?", "curious"),
            ("PuppySneeze", 141, 0, "Hapciu! Miroase a aventură!", "curious"),
            ("CloseInspect", 2610, 0, "Încălțări pe podea! Le păzesc!", "curious"),
            ("PlayDead", 2601, 47012, "Vai, m-a doborât papucul!", "startled"),
            ("ActCute", 2607, 47019, "Mergem afară la plimbare?", "affection"),
        ),
    ),
    "sock": ObjectProfile(
        ro_name="o șosetă",
        priority=3,
        cooldown_sec=65.0,
        min_conf=0.38,
        reactions=(
            ("PuppySniff", 142, 0, "O șosetă rătăcită! Unde e perechea?", "curious"),
            ("PuppySneeze", 141, 0, "Hapciu! Șosetă suspectă!", "startled"),
            ("BreakWind", 2605, 47016, "Ups, nu era de la mine!", "playful"),
            ("MakeFace", 280030, 47028, "Cine a lăsat șoseta pe jos?", "playful"),
            ("PuppySpin", 28001, 44002, "Am găsit o șosetă!", "playful"),
        ),
    ),
    "toy": ObjectProfile(
        ro_name="o jucărie",
        priority=3,
        cooldown_sec=60.0,
        min_conf=0.36,
        reactions=(
            ("PuppySpin", 28001, 44002, "O jucărie! Hai să ne jucăm!", "playful"),
            ("PingPong", 144, 0, "Jucărie nouă pe podea!", "playful"),
            ("ActCute", 2607, 47019, "Pot să mă joc și eu?", "affection"),
            ("Kiss", 2606, 47018, "Ce jucărie simpatică!", "affection"),
            ("CloseInspect", 2610, 0, "Hmm, cum funcționează jucăria asta?", "curious"),
        ),
    ),
    "cable": ObjectProfile(
        ro_name="un cablu",
        priority=3,
        cooldown_sec=75.0,
        min_conf=0.40,
        reactions=(
            ("Electric", 270050, 42007, "Bzzzt! Atenție la cablu!", "startled"),
            ("WearArmor", 27005, 42017, "Un cablu pe jos! Îl ocolesc!", "startled"),
            ("Shy", 28007, 44003, "Nu vreau să mă încurc în fire!", "startled"),
            ("CloseInspect", 2610, 0, "Hopa, un fir pe podea!", "startled"),
        ),
    ),
    "ball": ObjectProfile(
        ro_name="o minge",
        priority=3,
        cooldown_sec=60.0,
        min_conf=0.36,
        reactions=(
            ("PuppySpin", 28001, 44002, "O minge! Hai la joacă!", "playful"),
            ("PingPong", 144, 0, "Prinde mingea!", "playful"),
            ("HeyHa", 27009, 42011, "Pasează mingea!", "playful"),
            ("CloseInspect", 2610, 0, "Mingiuțo, mișcă-te!", "curious"),
            ("ActCute", 2607, 47019, "Arunc-o, te rog!", "affection"),
        ),
    ),
    "pet_mess": ObjectProfile(
        ro_name="o surpriză pe podea",
        priority=3,
        cooldown_sec=90.0,
        min_conf=0.46,
        strict_confirm=True,
        reactions=(
            ("MakeFace", 280030, 47028, "Vaiii, ocolesc zona asta!", "startled"),
            ("PlayDead", 2601, 47012, "Alarmă pe podea! Mă retrag!", "startled"),
            ("BreakWind", 2605, 47016, "Jur că nu am fost eu!", "startled"),
            ("PuppySneeze", 141, 0, "Hapciu! Trebuie curățat aici!", "startled"),
        ),
    ),
    "bag": ObjectProfile(
        ro_name="o geantă",
        priority=3,
        cooldown_sec=100.0,
        min_conf=0.40,
        reactions=(
            ("PuppySniff", 142, 0, "Ce ascunzi în geantă?", "curious"),
            ("Pirate", 24009, 45004, "Caut comoara din geantă!", "playful"),
            ("Guard", 220100, 40033, "Păzesc bagajul ăsta!", "curious"),
            ("Spy", 240030, 45007, "Dacă pleci, ia-mă și pe mine!", "affection"),
        ),
    ),
    "box": ObjectProfile(
        ro_name="o cutie",
        priority=3,
        cooldown_sec=90.0,
        min_conf=0.40,
        reactions=(
            ("PuppySniff", 142, 0, "O cutie! Ce o fi înăuntru?", "curious"),
            ("Boo", 0, 45129, "Bau! E cineva în cutie?", "playful"),
            ("CloseInspect", 2610, 0, "A venit un colet nou?", "curious"),
            ("ActCute", 2607, 47019, "Încap și eu în cutie?", "affection"),
        ),
    ),
    "pillow": ObjectProfile(
        ro_name="o pernă",
        priority=2,
        cooldown_sec=120.0,
        min_conf=0.42,
        reactions=(
            ("Sloth", 25008, 43006, "Ce pernă moale... mă ia somnul!", "sleepy"),
            ("CatLick", 25002, 43001, "Loc perfect de lenevit!", "sleepy"),
            ("Snore", 0, 45130, "Cinci minute pe pernă!", "sleepy"),
            ("PuppySniff", 142, 0, "Verific dacă e pufoasă!", "curious"),
        ),
    ),
    "trash_can": ObjectProfile(
        ro_name="coșul de gunoi",
        priority=2,
        cooldown_sec=140.0,
        min_conf=0.44,
        reactions=(
            ("PuppySniff", 142, 0, "Mmm, mai bine nu caut aici!", "curious"),
            ("MakeFace", 280030, 47028, "Coșul de gunoi! Trec mai departe!", "startled"),
            ("BreakWind", 2605, 47016, "Ups, miroase ciudat pe aici!", "playful"),
            ("Shy", 28007, 44003, "Promit că nu-l răstorn!", "affection"),
        ),
    ),

    # ── Static Background Furniture (Priority 1, Long Cooldown, Animal-Only in Rare Mode!) ──
    "tv": ObjectProfile(
        ro_name="televizorul",
        priority=1,
        cooldown_sec=380.0,
        min_conf=0.46,
        reactions=(
            ("UFO", 2400100, 45012, "Ce film bun dă azi?", "curious"),
            ("Sing", 24001, 45002, "Fac eu spectacol!", "playful"),
            ("Beatbox", 24005, 45003, "Concert live!", "playful"),
            ("SongCanCan", 0, 45107, "Și acum, spectacolul meu!", "playful"),
        ),
    ),
    "couch": ObjectProfile(
        ro_name="canapeaua",
        priority=1,
        cooldown_sec=450.0,
        min_conf=0.48,
        reactions=(
            ("Sloth", 25008, 43006, "Ce comodă pare canapeaua...", "sleepy"),
            ("CatLick", 25002, 43001, "Loc perfect de lenevit!", "sleepy"),
            ("PuppySniff", 142, 0, "Verific canapeaua!", "curious"),
            ("Snore", 0, 45130, "Numai cinci minute de somn!", "sleepy"),
        ),
    ),
    "bed": ObjectProfile(
        ro_name="patul",
        priority=1,
        cooldown_sec=450.0,
        min_conf=0.48,
        reactions=(
            ("Sloth", 25008, 43006, "Zzz... încă nu dorm!", "sleepy"),
            ("PuppySneeze", 141, 0, "Hapciu!", "curious"),
            ("Snore", 0, 45130, "Sforrr... eu am adormit deja!", "sleepy"),
        ),
    ),
    "chair": ObjectProfile(
        ro_name="un scaun",
        priority=1,
        cooldown_sec=480.0,
        min_conf=0.50,
        reactions=(
            ("PuppySniff", 142, 0, "Patru picioare și stă pe loc!", "curious"),
            ("FlyBuzz", 143, 0, "Salut, scaunule!", "curious"),
            ("EarWiggle", 22020, 40024, "Eu măcar am roți!", "playful"),
        ),
    ),
    "dining table": ObjectProfile(
        ro_name="masa",
        priority=1,
        cooldown_sec=480.0,
        min_conf=0.50,
        reactions=(
            ("PuppySniff", 142, 0, "A rămas ceva bun pe masă?", "curious"),
            ("PingPong", 144, 0, "Masă de ping-pong!", "playful"),
            ("FlyBuzz", 143, 0, "Explorez pe lângă masă!", "curious"),
        ),
    ),
    "bench": ObjectProfile(
        ro_name="o bancă",
        priority=1,
        cooldown_sec=480.0,
        min_conf=0.52,
        reactions=(("Sloth", 25008, 43006, "Pauză mică!", "sleepy"),),
    ),
    "sink": ObjectProfile(
        ro_name="chiuveta",
        priority=1,
        cooldown_sec=380.0,
        min_conf=0.52,
        reactions=(("Water", 270070, 42009, "Apă! Stau uscată!", "startled"),),
    ),
}

IGNORED_CLASSES = {"person", "rug"}

# Semantic groups shared with ProactiveArbitrator, obstacle handler, and spatial/chat loops
FLOOR_HAZARD_CLASSES = frozenset({"cable", "pet_mess", "scissors", "knife"})
FLOOR_PLAY_CLASSES = frozenset({
    "toy", "ball", "sports ball", "shoe", "sock", "box", "frisbee", "teddy bear", "cat", "dog",
})
FLOOR_COZY_CLASSES = frozenset({"couch", "bed", "pillow"})

_FLOOR_EN_NAMES: Dict[str, str] = {
    "shoe": "a shoe",
    "sock": "a sock",
    "toy": "a toy",
    "cable": "a cable",
    "ball": "a ball",
    "pet_mess": "a mess on the floor",
    "bag": "a bag",
    "box": "a box",
    "pillow": "a pillow",
    "trash_can": "a trash can",
    "rug": "a rug",
}
_FLOOR_EN_QUIPS: Dict[str, Tuple[str, ...]] = {
    "shoe": ("Whose shoe is this?", "Shoes on the floor! Going for a walk?", "Sniff check on this shoe!"),
    "sock": ("A stray sock! Where's its pair?", "Who left a sock on the floor?", "Found a runaway sock!"),
    "toy": ("A toy! Let's play!", "Can I play with this toy too?", "New toy on the floor!"),
    "cable": ("Watch out, a cable!", "Going around this wire!", "Don't want to tangle in cables!"),
    "ball": ("A ball! Let's play!", "Roll the ball to me!", "Catch the ball!"),
    "pet_mess": ("Whoa, steering clear of this spot!", "I swear it wasn't me!", "Floor alert, backing up!"),
    "bag": ("What's hiding in this bag?", "Guarding the bag!", "If you're leaving, take me too!"),
    "box": ("A box! What's inside?", "Did a package arrive?", "Can I fit inside this box?"),
    "pillow": ("Such a cozy pillow...", "Five minute nap time!", "Checking how fluffy it is!"),
    "trash_can": ("Better not dig in the trash!", "I promise I won't tip it over!", "Moving past the trash can!"),
}


def normalize_voice_mode(raw: Any, default: str = "rare") -> str:
    if isinstance(raw, bool):
        return "rare" if raw else "animal"
    s = str(raw or "").strip().lower()
    if s in VALID_VOICE_MODES:
        return s
    if s in ("off", "none", "silent", "false", "0"):
        return "animal"
    if s in ("on", "true", "1", "always", "full"):
        return "chatty"
    return default


# ----------------------------------------------------------------------------
# Persistent C++ yolo_worker subprocess client (strict select() timeout + idle unload)
# ----------------------------------------------------------------------------

class YoloWorkerClient:
    """Thread-safe persistent client for native C++ ``yolo_worker --serve``."""

    def __init__(
        self,
        worker_bin: str = "/userdata/loona_hal/bin/yolo_worker",
        model_path: str = "/userdata/loona_hal/models/yolo26n_416.onnx",
        labels_path: Optional[str] = None,
        threads: int = 2,
        conf: float = 0.36,
        min_luma: float = 20.0,
        min_edge: float = 3.0,
        timeout_sec: float = 5.0,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ):
        self.worker_bin = str(worker_bin)
        self.model_path = str(model_path)
        self.labels_path = str(labels_path) if labels_path else ""
        self.threads = max(1, min(4, int(threads)))
        self.conf = float(conf)
        self.min_luma = float(min_luma)
        self.min_edge = float(min_edge)
        self.timeout_sec = float(timeout_sec)
        self._log_cb = log_cb

        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._next_id = 1
        self._meta: Dict[str, Any] = {}
        self._last_err: str = ""
        self._last_used_mono: float = 0.0

    def _resolved_labels_path(self) -> str:
        if self.labels_path and os.path.isfile(self.labels_path):
            return self.labels_path
        if self.model_path:
            p = pathlib.Path(self.model_path)
            for cand in (p.with_suffix(".labels.txt"), pathlib.Path(self.model_path + ".labels.txt")):
                if cand.is_file():
                    return str(cand)
        return ""

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, "yolo_worker", msg)
            except Exception:
                pass

    def is_available(self) -> bool:
        return (
            bool(self.worker_bin)
            and os.path.isfile(self.worker_bin)
            and os.access(self.worker_bin, os.X_OK)
            and bool(self.model_path)
            and os.path.isfile(self.model_path)
        )

    @staticmethod
    def _readline_timeout(fd: int, timeout_sec: float) -> str:
        """Read one newline-terminated UTF-8 line with strict select() deadline."""
        deadline = time.monotonic() + max(0.2, float(timeout_sec))
        buf = bytearray()
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"yolo_worker read timeout after {timeout_sec:.1f}s")
            rlist, _, _ = select.select([fd], [], [], rem)
            if not rlist:
                raise TimeoutError(f"yolo_worker read timeout after {timeout_sec:.1f}s")
            chunk = os.read(fd, 4096)
            if not chunk:
                raise RuntimeError("yolo_worker EOF")
            buf.extend(chunk)
            nl = buf.find(b"\n")
            if nl >= 0:
                return bytes(buf[:nl]).decode("utf-8", "replace").strip()
            if len(buf) > 1024 * 1024:
                raise RuntimeError("yolo_worker line exceeded 1 MiB")

    def _kill_locked(self) -> None:
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                if p.stdout:
                    p.stdout.close()
            except Exception:
                pass
            try:
                p.terminate()
                p.wait(timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _ensure_started_locked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._kill_locked()
        if not self.is_available():
            self._last_err = f"missing worker ({self.worker_bin}) or model ({self.model_path})"
            return False
        env = os.environ.copy()
        extra_paths = ["/userdata/loona_hal/lib", "/lib", "/usr/lib"]
        cur_ld = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = ":".join(extra_paths + ([cur_ld] if cur_ld else []))
        cmd = [
            self.worker_bin,
            "--model",
            self.model_path,
            "--threads",
            str(self.threads),
            "--conf",
            f"{self.conf:.2f}",
            "--min-luma",
            f"{self.min_luma:.1f}",
            "--min-edge",
            f"{self.min_edge:.1f}",
            "--serve",
        ]
        lbl_file = self._resolved_labels_path()
        if lbl_file:
            cmd.extend(["--labels", lbl_file])
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                bufsize=0,
            )
            try:
                oom_p = pathlib.Path(f"/proc/{proc.pid}/oom_score_adj")
                if oom_p.exists():
                    oom_p.write_text("600\n", encoding="ascii")
            except OSError:
                pass
            assert proc.stdout is not None
            line = self._readline_timeout(proc.stdout.fileno(), timeout_sec=10.0)
            meta = json.loads(line)
            if not isinstance(meta, dict) or not meta.get("ready"):
                self._last_err = f"yolo_worker bad ready line: {line[:120]}"
                proc.kill()
                return False
            self._proc = proc
            self._meta = meta
            self._last_err = ""
            self._last_used_mono = time.monotonic()
            self._log(
                "INFO",
                f"Ready {meta.get('input_w')}x{meta.get('input_h')} load={meta.get('load_ms', 0):.0f}ms "
                f"rss={meta.get('rss_mb', 0):.1f}MB model={pathlib.Path(self.model_path).name}",
            )
            return True
        except Exception as exc:
            self._last_err = str(exc)
            self._log("WARN", f"Failed starting yolo_worker: {exc}")
            self._kill_locked()
            return False

    def detect(self, image_path: str, *, conf: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            if not self._ensure_started_locked():
                return {"ok": False, "err": self._last_err or "worker_unavailable", "detections": []}
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            req_id = self._next_id
            self._next_id += 1
            payload: Dict[str, Any] = {
                "id": req_id,
                "image": str(image_path),
                "conf": float(self.conf if conf is None else conf),
                "min_luma": self.min_luma,
                "min_edge": self.min_edge,
            }
            wire = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                self._proc.stdin.write(wire)
                self._proc.stdin.flush()
                raw = self._readline_timeout(self._proc.stdout.fileno(), timeout_sec=self.timeout_sec)
                res = json.loads(raw)
                if isinstance(res, dict):
                    self._last_used_mono = time.monotonic()
                    if "rss_mb" in res:
                        self._meta["rss_mb"] = res["rss_mb"]
                    return res
                raise RuntimeError("yolo_worker invalid json")
            except Exception as exc:
                self._last_err = str(exc)
                self._log("WARN", f"yolo_worker error ({exc}); recycling worker")
                self._kill_locked()
                return {"ok": False, "err": str(exc), "detections": []}

    def unload(self, reason: str = "idle") -> bool:
        """Stop the idle worker to reclaim ~50 MB RAM during sleep/charging."""
        with self._lock:
            if self._proc is None:
                return False
            was_alive = self._proc.poll() is None
            if was_alive and self._proc.stdin is not None:
                try:
                    self._proc.stdin.write(b'{"id":0,"cmd":"quit"}\n')
                    self._proc.stdin.flush()
                except Exception:
                    pass
            self._kill_locked()
            if was_alive:
                self._log("INFO", f"Unloaded yolo_worker ({reason}) to save RAM")
            return was_alive

    def unload_if_idle(self, idle_sec: float = 300.0) -> bool:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return False
            if self._last_used_mono > 0 and (time.monotonic() - self._last_used_mono) < idle_sec:
                return False
        return self.unload(reason=f"idle>{int(idle_sec)}s")

    def status(self) -> Dict[str, Any]:
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
            lbl_file = self._resolved_labels_path()
            return {
                "available": self.is_available(),
                "running": alive,
                "model": pathlib.Path(self.model_path).name if self.model_path else "",
                "labels": pathlib.Path(lbl_file).name if lbl_file else "coco80",
                "classes": int(self._meta.get("classes", 0) or 0),
                "input_w": int(self._meta.get("input_w", 0) or 0),
                "input_h": int(self._meta.get("input_h", 0) or 0),
                "rss_mb": round(float(self._meta.get("rss_mb", 0.0) or 0.0), 1) if alive else 0.0,
                "last_err": self._last_err,
            }

    def close(self) -> None:
        self.unload(reason="shutdown")


# ----------------------------------------------------------------------------
# 8x8 ToF Spatial Distance Fusion
# ----------------------------------------------------------------------------

# ToF columns (or rows) per picture width: the camera sees wider (77 deg) than the ToF (45 deg)
_TOF_CELLS_PER_PICTURE_W = 8.0 * math.tan(math.radians(CAMERA_HFOV_DEG / 2)) / math.tan(math.radians(TOF_FOV_DEG / 2))
_PICTURE_H_OVER_W = 0.75  # 320x240


def estimate_object_distance_mm(
    tof_snap: Optional[Dict[str, Any]],
    cx: float,
    cy: float = 0.5,
) -> Optional[int]:
    """Estimate object distance in mm by fusing bounding-box center with 8x8 VL53L5CX ToF.

    None for objects at the sides of the picture, where the ToF does not reach. Up and down the nearest row is used
    instead, since the tilt between camera and ToF has not been measured.
    """
    if not isinstance(tof_snap, dict) or not tof_snap.get("valid"):
        return None
    dists = tof_snap.get("distances_mm") or tof_snap.get("d")
    stats = tof_snap.get("statuses") or tof_snap.get("s")
    if not isinstance(dists, list) or len(dists) < 64:
        return None
    col = 3.5 + (cx - 0.5) * _TOF_CELLS_PER_PICTURE_W
    row = 3.5 + (cy - 0.5) * _TOF_CELLS_PER_PICTURE_W * _PICTURE_H_OVER_W
    if not -0.5 <= col <= 7.5:
        return None
    col_c = max(0, min(7, int(round(col))))
    row_c = max(1, min(6, int(round(row))))
    cols = sorted({max(0, col_c - 1), col_c, min(7, col_c + 1)})
    rows = sorted({max(1, row_c - 1), row_c, min(6, row_c + 1)})
    vals: List[int] = []
    for r in rows:
        for c in cols:
            idx = r * 8 + c
            d = int(dists[idx])
            st = int(stats[idx]) if isinstance(stats, list) and len(stats) == 64 else 5
            if st in (5, 6, 9, 10) and 60 <= d <= 3800:
                vals.append(d)
    if not vals:
        return None
    vals.sort()
    return vals[len(vals) // 4]


def tof_front_clearance_mm(tof_snap: Optional[Dict[str, Any]]) -> Optional[int]:
    """Return conservative minimum front obstacle distance across center 4x4 ToF cells."""
    if not isinstance(tof_snap, dict) or not tof_snap.get("valid"):
        return None
    dists = tof_snap.get("distances_mm") or tof_snap.get("d")
    stats = tof_snap.get("statuses") or tof_snap.get("s")
    if not isinstance(dists, list) or len(dists) < 64:
        return None
    vals: List[int] = []
    for r in (2, 3, 4, 5):
        for c in (2, 3, 4, 5):
            idx = r * 8 + c
            d = int(dists[idx])
            st = int(stats[idx]) if isinstance(stats, list) and len(stats) == 64 else 5
            if st in (5, 6, 9, 10) and 40 <= d <= 3500:
                vals.append(d)
    return min(vals) if vals else None


# The COCO classes she recognises without having a reaction for them
_OTHER_RO_NAMES = {
    "person": "o persoană", "rug": "un covor", "bus": "un autobuz", "truck": "un camion",
    "traffic light": "un semafor", "fire hydrant": "un hidrant",
    "stop sign": "un semn de oprire", "parking meter": "un aparat de parcare", "skis": "niște schiuri", "snowboard": "un snowboard",
    "baseball glove": "o mănușă de baseball", "surfboard": "o placă de surf", "fork": "o furculiță", "spoon": "o lingură",
}


def enrich_detections(raw: List[Dict[str, Any]], tof_snap: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """YOLO boxes with a Romanian name and a distance, as the page and the reactions use them."""
    out: List[Dict[str, Any]] = []
    for d in raw or []:
        lbl = str(d.get("label") or "").strip().lower()
        cx = float(d.get("cx") or 0.5)
        cy = float(d.get("cy") or 0.5)
        prof = OBJECT_PROFILES.get(lbl)
        out.append({
            "label": lbl,
            "ro_name": prof.ro_name if prof else _OTHER_RO_NAMES.get(lbl, lbl),
            "conf": round(float(d.get("conf") or 0.0), 3),
            "cx": round(cx, 3),
            "cy": round(cy, 3),
            "w": round(float(d.get("w") or 0.0), 3),
            "h": round(float(d.get("h") or 0.0), 3),
            "area": round(float(d.get("area") or 0.0), 4),
            "distance_mm": estimate_object_distance_mm(tof_snap, cx, cy),
            "interactive": bool(prof is not None and lbl not in IGNORED_CLASSES),
            "hazard": bool(lbl in FLOOR_HAZARD_CLASSES),
        })
    return out


def _spoken_distance(mm: int, en: bool) -> str:
    if mm >= 950:
        m = f"{mm / 1000:.1f}"
        return f"about {m} meters away" if en else f"cam la {m.replace('.', ',')} metri"
    cm = max(10, int(round(mm / 100.0)) * 10)
    return f"about {cm} centimeters away" if en else f"cam la {cm} {'de ' if cm >= 20 else ''}centimetri"


def describe_detections(dets: List[Dict[str, Any]], lang: str = "ro", min_conf: float = 0.40) -> str:
    """"o pisică, cam la 1,1 metri, și o cană": the biggest things in the picture, each kind once. Empty when unsure of all."""
    code = resolve_lang_code(lang, default="ro")
    ro = code == "ro"
    en = code == "en"
    pack = None if (ro or en) else get_locale_pack(code)
    kinds: Dict[str, List[Dict[str, Any]]] = {}
    for d in sorted(dets, key=lambda x: -x["area"]):
        prof = OBJECT_PROFILES.get(d["label"])
        if d["conf"] >= max(min_conf, prof.min_conf if prof else 0.0):
            kinds.setdefault(d["label"], []).append(d)
    parts: List[str] = []
    for label, same in list(kinds.items())[:4]:
        if label == "person" and len(same) > 1:
            if ro:
                name = f"{len(same)} persoane"
            elif en:
                name = f"{len(same)} people"
            else:
                name = pack.msg("people_plural", default=f"{len(same)} people", n=len(same)) if pack else f"{len(same)} people"
        elif ro:
            name = same[0]["ro_name"]
        elif en:
            if label in _FLOOR_EN_NAMES:
                name = _FLOOR_EN_NAMES[label]
            elif label in ("scissors", "skis", "broccoli"):
                name = label
            else:
                name = f"{'an' if label[0] in 'aeiou' else 'a'} {'TV' if label == 'tv' else label}"
        else:
            loc_name = pack.object_name(label) if pack else label
            if loc_name == label:
                if label in _FLOOR_EN_NAMES:
                    name = _FLOOR_EN_NAMES[label]
                elif label in ("scissors", "skis", "broccoli"):
                    name = label
                else:
                    name = f"{'an' if label[0] in 'aeiou' else 'a'} {'TV' if label == 'tv' else label}"
            else:
                name = loc_name
        mm = min((d["distance_mm"] for d in same if d["distance_mm"]), default=None)
        if mm:
            dist_txt = _spoken_distance(mm, en) if (ro or en) else (pack.format_distance(mm) if pack else _spoken_distance(mm, True))
            parts.append(f"{name}, {dist_txt}")
        else:
            parts.append(name)
    if len(parts) < 2:
        return "".join(parts)
    comma = "," if ", " in parts[-2] else ""
    if ro:
        conj = "și"
    elif en:
        conj = "and"
    else:
        conj = pack.msg("list_and", default="and") if pack else "and"
    return f"{', '.join(parts[:-1])}{comma} {conj} {parts[-1]}"


# ----------------------------------------------------------------------------
# Object Curiosity Decision Engine
# ----------------------------------------------------------------------------

@dataclass
class ObjectCuriosityConfig:
    enabled: bool = True
    voice_mode: str = "rare"       # "animal" | "rare" (recommended) | "chatty"
    voice_rare_prob: float = 0.45  # Probability of short quip on priority>=2 in "rare" mode
    voice_cooldown_sec: float = 90.0
    scan_interval_sec: float = 4.0
    reaction_interval_sec: float = 24.0
    face_idle_sec: float = 22.0
    min_conf: float = 0.38
    min_area: float = 0.012
    max_area: float = 0.85         # Reject full-frame close-up wall/tablecloth blurs
    min_battery_pct: int = 22
    seed: int = 0

    def __post_init__(self) -> None:
        self.voice_mode = normalize_voice_mode(self.voice_mode, default="rare")


@dataclass
class ObjectReactionDecision:
    label: str
    ro_name: str
    conf: float
    cx: float
    cy: float
    area: float
    distance_mm: Optional[int]
    priority: int
    intent_name: str
    direct_state_id: int   # Direct verified material.db state_id (zero Mode 4 listening flash!)
    event_code: int        # Fallback material.db event_code (0 for pure Mode 1 states 141..144)
    quip_ro: str           # Non-empty ONLY when voice_mode decides to speak
    stance: str            # "curious" | "playful" | "startled" | "affection" | "sleepy"
    turn_err: float        # Signed horizontal offset cx - 0.5 (-0.5..+0.5) for proportional pivot
    look_waist: int        # Safe waist/head target 340..500 aimed at cy
    step_mode: str         # "creep" | "recoil" | "none" (ToF-gated micro-approach or startled step-back)
    all_labels: List[str] = field(default_factory=list)


class ObjectCuriosityEngine:
    """Thread-safe novelty tracker, temporal confirmer, and natural pet reaction selector."""

    def __init__(self, cfg: Optional[ObjectCuriosityConfig] = None):
        self.cfg = cfg or ObjectCuriosityConfig()
        self._lock = threading.Lock()
        self._rng = random.Random(self.cfg.seed if self.cfg.seed else None)

        self._last_scan_mono = 0.0
        self._last_reaction_mono = 0.0
        self._last_voice_quip_mono = 0.0
        self._label_cooldowns: Dict[str, float] = {}
        self._prev_seen: Dict[str, float] = {}
        self._last_anim_by_label: Dict[str, str] = {}

        # Live telemetry for Web UI / logs
        self._scans_count = 0
        self.looks_count = 0  # scans that gave a usable answer (no error, no blur): last_detections is from this one
        self._reactions_count = 0
        self._voice_quips_count = 0
        self._last_scan_ts = 0.0
        self._last_infer_ms = 0.0
        self._last_luma = 0.0
        self._last_edge = 0.0
        self._last_dark = False
        self._last_blur = False
        self._last_detections: List[Dict[str, Any]] = []
        self._last_reaction: Optional[Dict[str, Any]] = None
        self._last_skip_reason: str = ""
        # Short-term visual scene memory shared across chat, Live Voice, proactive, and spatial loops
        self._scene_memory: Dict[str, Dict[str, Any]] = {}

    def _record_scene_locked(self, enriched: List[Dict[str, Any]], now: float) -> None:
        """Merge fresh YOLO sightings into rolling 3-minute short-term scene memory."""
        cutoff = now - 180.0
        for k in [k for k, v in self._scene_memory.items() if float(v.get("seen_mono", 0.0)) < cutoff]:
            del self._scene_memory[k]
        for item in enriched:
            lbl = str(item.get("label") or "").strip().lower()
            if not lbl or lbl == "person":
                continue
            prof = OBJECT_PROFILES.get(lbl)
            eff_min = max(self.cfg.min_conf, prof.min_conf) if prof else self.cfg.min_conf
            if float(item.get("conf", 0.0)) < eff_min:
                continue
            prev = self._scene_memory.get(lbl)
            prev_cnt = int(prev.get("count", 0)) if prev else 0
            self._scene_memory[lbl] = {
                "label": lbl,
                "ro_name": item.get("ro_name") or (prof.ro_name if prof else _OTHER_RO_NAMES.get(lbl, lbl)),
                "conf": float(item.get("conf", 0.0)),
                "area": float(item.get("area", 0.0)),
                "cx": float(item.get("cx", 0.5)),
                "cy": float(item.get("cy", 0.5)),
                "distance_mm": item.get("distance_mm"),
                "hazard": bool(lbl in FLOOR_HAZARD_CLASSES),
                "priority": int(prof.priority) if prof else 0,
                "seen_mono": now,
                "count": prev_cnt + 1,
            }
        if len(self._scene_memory) > 24:
            oldest = sorted(self._scene_memory.items(), key=lambda kv: float(kv[1].get("seen_mono", 0.0)))
            for k, _ in oldest[: len(self._scene_memory) - 24]:
                del self._scene_memory[k]

    def note_external_detections(
        self,
        raw_detections: List[Dict[str, Any]],
        *,
        tof_snap: Optional[Dict[str, Any]] = None,
        now_mono: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Share YOLO detections from other callers (e.g. spatial mapping / live boxes) into scene memory."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        enriched = enrich_detections(raw_detections, tof_snap)
        with self._lock:
            self._record_scene_locked(enriched, now)
        return enriched

    def recent_scene(self, *, max_age_sec: float = 90.0, now_mono: Optional[float] = None) -> List[Dict[str, Any]]:
        """Return recent non-person objects seen around Loona, freshest & highest-priority first."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        cutoff = now - max(1.0, float(max_age_sec))
        with self._lock:
            items = []
            for v in self._scene_memory.values():
                seen_m = float(v.get("seen_mono", 0.0))
                if seen_m < cutoff:
                    continue
                row = dict(v)
                row["age_sec"] = round(max(0.0, now - seen_m), 1)
                items.append(row)
        items.sort(key=lambda x: (-int(x.get("hazard", False)), -int(x.get("priority", 0)), float(x.get("age_sec", 999.0))))
        return items

    def nearby_hazard(
        self,
        *,
        max_age_sec: float = 20.0,
        max_distance_mm: int = 950,
        now_mono: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Return closest recent floor hazard (cable/pet_mess/scissors/knife) if within range or large in frame."""
        for item in self.recent_scene(max_age_sec=max_age_sec, now_mono=now_mono):
            if not item.get("hazard"):
                continue
            d = item.get("distance_mm")
            if (d is not None and int(d) <= max_distance_mm) or float(item.get("area", 0.0)) >= 0.04:
                return item
        return None

    def format_for_prompt(self, *, lang: str = "ro", max_age_sec: float = 90.0, now_mono: Optional[float] = None) -> str:
        """Compact 1-sentence recent visual context for chat LLM & Live Voice prompts."""
        items = [x for x in self.recent_scene(max_age_sec=max_age_sec, now_mono=now_mono) if x.get("label") != "rug"]
        if not items:
            return ""
        desc = describe_detections(items[:5], lang=lang, min_conf=self.cfg.min_conf)
        if not desc:
            return ""
        freshest = int(round(min(float(x.get("age_sec", 0.0)) for x in items[:5])))
        code = resolve_lang_code(lang, default="ro")
        if code == "ro":
            ago = "chiar acum" if freshest <= 5 else f"acum ~{freshest}s"
            return (
                f"Obiecte văzute recent cu camera pe lângă tine ({ago}): {desc}. "
                "Menționează-le natural doar dacă are legătură cu ce te întreabă persoana."
            )
        ago = "just now" if freshest <= 5 else f"~{freshest}s ago"
        return (
            f"Objects recently spotted nearby with your camera ({ago}): {desc}. "
            "Mention them naturally only when relevant to what the user says."
        )

    def update_config(
        self,
        *,
        enabled: Optional[bool] = None,
        voice_mode: Optional[str] = None,
        voice_enabled: Optional[bool] = None,
        reaction_interval_sec: Optional[float] = None,
        scan_interval_sec: Optional[float] = None,
        min_conf: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if enabled is not None:
                self.cfg.enabled = bool(enabled)
            if voice_mode is not None:
                self.cfg.voice_mode = normalize_voice_mode(voice_mode, default=self.cfg.voice_mode)
            elif voice_enabled is not None:
                self.cfg.voice_mode = "rare" if bool(voice_enabled) else "animal"
            if reaction_interval_sec is not None:
                self.cfg.reaction_interval_sec = max(8.0, min(600.0, float(reaction_interval_sec)))
            if scan_interval_sec is not None:
                self.cfg.scan_interval_sec = max(1.5, min(30.0, float(scan_interval_sec)))
            if min_conf is not None:
                self.cfg.min_conf = max(0.25, min(0.85, float(min_conf)))
        return self.snapshot()

    def should_scan(self, *, now_mono: Optional[float] = None, force: bool = False) -> bool:
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            if not self.cfg.enabled and not force:
                return False
            if force:
                return True
            return (now - self._last_scan_mono) >= self.cfg.scan_interval_sec

    def _pick_reaction(self, label: str, profile: ObjectProfile) -> ReactionSpec:
        pool = list(profile.reactions)
        if len(pool) <= 1:
            return pool[0]
        last_anim = self._last_anim_by_label.get(label, "")
        filtered = [r for r in pool if r[0] != last_anim]
        return self._rng.choice(filtered if filtered else pool)

    def _should_speak_quip(self, priority: int, now: float, *, force: bool) -> bool:
        mode = self.cfg.voice_mode
        if mode == "animal":
            return False
        if mode == "chatty":
            if force:
                return True
            return (now - self._last_voice_quip_mono) >= 25.0
        # "rare" (recommended natural pet feel): NEVER talk to static chairs/tables/couches!
        if priority < 2:
            return False
        if force:
            return True
        if self._last_voice_quip_mono > 0 and (now - self._last_voice_quip_mono) < self.cfg.voice_cooldown_sec:
            return False
        return self._rng.random() < self.cfg.voice_rare_prob

    @staticmethod
    def _compute_look_waist(cy: float) -> int:
        # Map object vertical position (0=top of frame .. 1=bottom of frame) into safe waist range 340..500
        # (neutral ~410 verified in native_music_dance.py: higher cy -> look slightly down, lower cy -> look up)
        clamped = max(0.10, min(0.90, float(cy)))
        val = int(round(500.0 - (clamped - 0.10) * (160.0 / 0.80)))
        return max(340, min(500, val))

    @staticmethod
    def _compute_step_mode(stance: str, dist_mm: Optional[int], front_clear_mm: Optional[int]) -> str:
        if dist_mm is None:
            return "none"
        if stance == "startled" and dist_mm < 950:
            return "recoil"
        if stance in ("curious", "playful") and 520 <= dist_mm <= 1600:
            if front_clear_mm is not None and front_clear_mm >= 500:
                return "creep"
        return "none"

    def ingest_scan(
        self,
        scan_res: Dict[str, Any],
        *,
        tof_snap: Optional[Dict[str, Any]] = None,
        allow_react: bool = True,
        force_react: bool = False,
        obstacle_triggered: bool = False,
        now_mono: Optional[float] = None,
        lang: str = "ro",
    ) -> Optional[ObjectReactionDecision]:
        """Record a YOLO scan result and optionally choose a lifelike pet reaction."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            self._last_scan_mono = now
            self._last_scan_ts = time.time()
            self._scans_count += 1
            self._last_infer_ms = float(scan_res.get("infer_ms") or scan_res.get("total_ms") or 0.0)
            self._last_luma = float(scan_res.get("luma") or 0.0)
            self._last_edge = float(scan_res.get("edge") or 0.0)
            self._last_dark = bool(scan_res.get("dark", False))
            self._last_blur = bool(scan_res.get("blur", False))

            if not scan_res.get("ok"):
                self._last_skip_reason = str(scan_res.get("err") or "scan_failed")
                return None
            if self._last_dark:
                self.looks_count += 1
                self._last_detections = []
                self._last_skip_reason = "room_too_dark"
                return None
            if self._last_blur:
                self._last_skip_reason = "motion_blur"
                return None

            enriched = enrich_detections(list(scan_res.get("detections") or []), tof_snap)
            self._last_detections = enriched
            self.looks_count += 1
            self._record_scene_locked(enriched, now)

            # 2-frame anti-flicker temporal confirmation window
            fresh_prev: Dict[str, float] = {}
            confirmed_labels = set()
            win_sec = max(12.0, self.cfg.scan_interval_sec * 3.2)
            for item in enriched:
                lbl = item["label"]
                prev_ts = self._prev_seen.get(lbl, 0.0)
                if prev_ts > 0.0 and (now - prev_ts) <= win_sec:
                    confirmed_labels.add(lbl)
                fresh_prev[lbl] = now
            for k, ts in self._prev_seen.items():
                if k not in fresh_prev and (now - ts) <= max(10.0, self.cfg.scan_interval_sec * 2.5):
                    fresh_prev[k] = ts
            self._prev_seen = fresh_prev

            if not allow_react:
                self._last_skip_reason = "observe_only"
                return None

            eff_react_gap = self.cfg.reaction_interval_sec * (0.5 if obstacle_triggered else 1.0)
            if not force_react and self._last_reaction_mono > 0 and (now - self._last_reaction_mono) < eff_react_gap:
                self._last_skip_reason = "reaction_cooldown"
                return None

            best_score = -1.0
            best_item: Optional[Dict[str, Any]] = None
            best_prof: Optional[ObjectProfile] = None

            for item in enriched:
                lbl = item["label"]
                if lbl in IGNORED_CLASSES:
                    continue
                prof = OBJECT_PROFILES.get(lbl)
                if prof is None:
                    continue
                eff_min_conf = max(self.cfg.min_conf, prof.min_conf)
                if item["conf"] < eff_min_conf:
                    continue
                if not force_react:
                    if item["area"] < self.cfg.min_area or item["area"] > self.cfg.max_area:
                        continue
                    # Strict classes ALWAYS require 2-frame confirmation;
                    # obstacle-triggered scans (paused right in front of an object) or crisp floor detections can react on 1 frame
                    if prof.strict_confirm:
                        if lbl not in confirmed_labels:
                            continue
                    else:
                        strong_single = (
                            obstacle_triggered
                            or (item["conf"] >= max(eff_min_conf + 0.16, 0.58) and item["area"] >= 0.025)
                        )
                        if lbl not in confirmed_labels and not strong_single:
                            continue
                    cd_until = self._label_cooldowns.get(lbl, 0.0)
                    if now < cd_until:
                        continue
                dist_bonus = 0.0
                if item["distance_mm"] is not None:
                    if item["distance_mm"] <= 1200:
                        dist_bonus = 0.45
                    elif item["distance_mm"] <= 2200:
                        dist_bonus = 0.20
                center_bonus = 0.25 * (1.0 - min(1.0, abs(item["cx"] - 0.5) * 2.0))
                size_bonus = min(0.50, item["area"] * 2.2)
                hazard_bonus = 0.65 if lbl in FLOOR_HAZARD_CLASSES else 0.0
                score = prof.priority * 2.0 + item["conf"] + dist_bonus + center_bonus + size_bonus + hazard_bonus
                if score > best_score:
                    best_score = score
                    best_item = item
                    best_prof = prof

            if best_item is None or best_prof is None:
                self._last_skip_reason = "no_novel_object" if enriched else "no_objects"
                return None

            lbl = best_item["label"]
            intent_name, direct_st, ev_code, raw_quip, stance = self._pick_reaction(lbl, best_prof)
            if direct_st == 0:
                direct_st = self._rng.choice(extra_acts.STATES.get(intent_name) or [0])
            self._last_anim_by_label[lbl] = intent_name
            self._last_reaction_mono = now
            self._label_cooldowns[lbl] = now + best_prof.cooldown_sec
            self._reactions_count += 1
            self._last_skip_reason = ""

            want_voice = self._should_speak_quip(best_prof.priority, now, force=force_react)
            code = resolve_lang_code(lang, default="ro")
            loc_name = best_prof.ro_name
            loc_quip = raw_quip
            if code != "ro":
                pack = get_locale_pack(code)
                cand_name = pack.object_name(lbl)
                if cand_name and cand_name != lbl:
                    loc_name = cand_name
                elif lbl in _FLOOR_EN_NAMES:
                    loc_name = _FLOOR_EN_NAMES[lbl]
                cand_quips = pack.object_quips(lbl)
                if cand_quips:
                    loc_quip = self._rng.choice(cand_quips)
                elif lbl in _FLOOR_EN_QUIPS:
                    loc_quip = self._rng.choice(_FLOOR_EN_QUIPS[lbl])
            quip_out = loc_quip if want_voice else ""
            if quip_out:
                self._last_voice_quip_mono = now
                self._voice_quips_count += 1

            cx = float(best_item["cx"])
            cy = float(best_item["cy"])
            turn_err = cx - 0.5
            front_clear = tof_front_clearance_mm(tof_snap)
            step_mode = self._compute_step_mode(stance, best_item["distance_mm"], front_clear)

            dec = ObjectReactionDecision(
                label=lbl,
                ro_name=loc_name,
                conf=float(best_item["conf"]),
                cx=cx,
                cy=cy,
                area=float(best_item["area"]),
                distance_mm=best_item["distance_mm"],
                priority=best_prof.priority,
                intent_name=intent_name,
                direct_state_id=direct_st,
                event_code=ev_code,
                quip_ro=quip_out,
                stance=stance,
                turn_err=round(turn_err, 3),
                look_waist=self._compute_look_waist(cy),
                step_mode=step_mode,
                all_labels=[x["label"] for x in enriched],
            )
            self._last_reaction = {
                "ts": round(time.time(), 2),
                "label": dec.label,
                "ro_name": dec.ro_name,
                "conf": round(dec.conf, 3),
                "distance_mm": dec.distance_mm,
                "intent_name": dec.intent_name,
                "direct_state_id": dec.direct_state_id,
                "event_code": dec.event_code,
                "stance": dec.stance,
                "step_mode": dec.step_mode,
                "quip_ro": loc_quip,
                "spoke": bool(quip_out),
            }
            return dec

    def snapshot(self, worker_status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            active_cds = {
                k: round(v - now, 1)
                for k, v in self._label_cooldowns.items()
                if v > now
            }
            recent = [
                {
                    "label": v["label"],
                    "ro_name": v["ro_name"],
                    "conf": round(float(v["conf"]), 2),
                    "distance_mm": v["distance_mm"],
                    "hazard": bool(v.get("hazard")),
                    "age_sec": round(max(0.0, now - float(v["seen_mono"])), 1),
                }
                for v in sorted(
                    (x for x in self._scene_memory.values() if (now - float(x["seen_mono"])) <= 90.0),
                    key=lambda x: -float(x["seen_mono"]),
                )[:6]
            ]
            w_classes = int((worker_status or {}).get("classes") or 0)
            return {
                "enabled": self.cfg.enabled,
                "voice_mode": self.cfg.voice_mode,
                "voice_enabled": self.cfg.voice_mode != "animal",
                "scan_interval_sec": self.cfg.scan_interval_sec,
                "reaction_interval_sec": self.cfg.reaction_interval_sec,
                "min_conf": self.cfg.min_conf,
                "classes_supported": w_classes if w_classes > 0 else 80,
                "interactive_profiles": len(OBJECT_PROFILES),
                "scans_count": self._scans_count,
                "reactions_count": self._reactions_count,
                "voice_quips_count": self._voice_quips_count,
                "last_scan_ts": round(self._last_scan_ts, 2),
                "last_infer_ms": round(self._last_infer_ms, 1),
                "last_luma": round(self._last_luma, 1),
                "last_edge": round(self._last_edge, 1),
                "last_dark": self._last_dark,
                "last_blur": self._last_blur,
                "last_skip_reason": self._last_skip_reason,
                "last_detections": list(self._last_detections),
                "recent_scene": recent,
                "last_reaction": dict(self._last_reaction) if self._last_reaction else None,
                "active_cooldowns": active_cds,
                "worker": dict(worker_status) if worker_status else None,
            }
