"""Public-domain melodies, written as (MIDI note | None, beats)."""
from __future__ import annotations

import re

_N = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def M(txt: str):
    """'C4:1 D#4:.5 r:1' -> [(60, 1.0), ...]; ':beats' sticks until changed."""
    out, b = [], 1.0
    for w in txt.replace("|", " ").split():
        m = re.fullmatch(r"([A-Gr])([#b]?)(\d?)(?::([\d.]+))?", w)
        assert m, w
        if m[4]:
            b = float(m[4])
        out.append((None if m[1] == "r" else 12 * (int(m[3]) + 1) + _N[m[1]] + {"#": 1, "b": -1, "": 0}[m[2]], b))
    return out



# Checked against printed scores: Podul de piatra (8notes), Alunelu (bethsnotesplus).
PODUL_A = M("C4:1 C4 D4:.5 D4 E4:1 C4:1 | D4:1 D4 E4:.5 E4 C4:2")
PODUL_B = M("G4:1 G4 F4:.5 E4 E4:1 C4:1 | D4:1 D4 C4:.5 E4 G4:2")
PODUL_C = M("G4:1 G4 F4:.5 E4 E4:1 C4:1 | D4:1 D4 E4:.5 E4 C4:2")
ALUNELU_A = M("Bb4:.25 A4 Bb4 C5 Bb4 Ab4 G4 F4 Eb4:.5 F4 G4:1 | Bb4:.25 A4 Bb4 C5 Bb4 Ab4 G4 F4 Eb4:.5 D4 C4:1")
ALUNELU_B = M("Eb4:.5 G4 F4 F4 Eb4 G4 Bb4 Bb4 | Eb4 G4 F4 Bb4 Eb4 D4 C4 C4")
TWINKLE_A = M("C4:1 C4 G4 G4 A4 A4 G4:2 | F4:1 F4 E4 E4 D4 D4 C4:2")
TWINKLE_B = M("G4:1 G4 F4 F4 E4 E4 D4:2")
JACQUES = [M("C4:1 D4 E4 C4"), M("E4:1 F4 G4:2"), M("G4:.5 A4 G4 F4 E4:1 C4"), M("C4:1 G3 C4:2")]
MACDONALD_A = M("G4:1 G4 G4 D4 E4 E4 D4:2 | B4:1 B4 A4 A4 G4:3")
MACDONALD_ON = M("D4:1 G4 G4 G4 D4 E4 E4 D4:2 | B4:1 B4 A4 A4 G4:3")
CUCARACHA_A = M("C4:.5 C4 C4 F4:1.5 A4:1 C4:.5 C4 C4 F4:1.5 A4:1 r:1.5 | F4:1 F4:.5 E4:1 E4:.5 D4 D4 C4:2.5")
CUCARACHA_B = M("C4:.5 C4 C4 E4:1.5 G4:1 C4:.5 C4 C4 E4:1.5 G4:1 r:1.5 | C5:1 D5:.5 C5:1 Bb4:.5 A4 G4 F4:2.5")
CANCAN = M("D4:2 E4:.5 G4 F#4 E4 | A4:1 A4 A4:.5 B4 F#4 G4 | E4:1 E4 E4:.5 G4 F#4 E4 | D4 D5 C#5 B4 A4 G4 F#4 E4")
CANCAN_END = M("D4:2 E4:.5 G4 F#4 E4 | A4:1 A4 A4:.5 B4 F#4 G4 | E4:1 E4 E4:.5 G4 F#4 E4 | D4:.5 A4 E4 F#4 D4:2")
KOROBEINIKI = M("E5:1 B4:.5 C5 D5:1 C5:.5 B4 | A4:1 A4:.5 C5 E5:1 D5:.5 C5 | B4:1.5 C5:.5 D5:1 E5 | C5 A4 A4:2")
KOROBEINIKI_B = M("r:.5 D5:1 F5:.5 A5:1 G5:.5 F5 | E5:1.5 C5:.5 E5:1 D5:.5 C5 | B4:1 B4:.5 C5 D5:1 E5 | C5 A4 A4:2")
MOUNTAIN_A = M("B3:.5 C#4 D4 E4 F#4 D4 F#4:1 | F4:.5 C#4 F4:1 E4:.5 C4 E4:1 | B3:.5 C#4 D4 E4 F#4 D4 F#4 B4 | A4 F#4 D4 F#4 A4:2")
TELL_1 = M("B3:.25 B3 B3:.5 B3:.25 B3 B3:.5 B3:.25 B3 E4:.5 F#4 G#4 ")
TELL_2 = M("B3:.25 B3 B3:.5 B3:.25 B3 E4:.5 G#4:.25 G#4 F#4:.5 D#4 B3")
TELL_4 = M("B3:.25 B3 B3:.5 B3:.25 B3 B3:.5 E4:.25 G#4 B4:1.25 A4:.25 G#4 F#4 E4:.5 G#4 E4:1")

# Traditional or by composers long out of copyright
DANUBE = [M("D4:1 | D4 F#4 A4 | A4:2 r:1 | r:3 | r:2"), M("D4:1 | D4 F#4 A4 | A4:2 r:1 | r:3 | r:2"),
          M("D4:1 | D4 F#4 A4 | D5:2 r:1 | r:3 | r:2"), M("D4:1 | D4 F#4 A4 | D5:2 r:1 | r:3 | r:2")]
DANUBE_END = M("E4:1 | E4 G4 B4 | B4:3 | B4:1 G#4 A4 | F#5:3 | F#5:1 D5 F#4 | F#4:2 E4:1 | B4:2 A4:1 | D4:3")
FATE = M("G4:.5 G4 G4 Eb4:2.5 r:.5 F4:.5 F4 F4 D4:2.5")
FATE_RUN = M("G4:.5 G4 G4 Eb4:1 Ab4:.5 Ab4 Ab4 G4:1 Eb5:.5 Eb5 Eb5 C5:1.5 r:.5 | G4:.5 G4 G4 D4:1 Ab4:.5 Ab4 Ab4 G4:1 F5:.5 F5 F5 D5:1.5 r:.5")
RAGTIME_A = M("D4:.5 D#4 | E4 C5:1 E4:.5 C5:1 E4:.5 C5:3 C5:.5 D5 D#5 | E5 C5 D5 E5:1 B4:.5 D5:1 | C5:3")
RAGTIME_B = M("D4:.5 D#4 | E4 C5:1 E4:.5 C5:1 E4:.5 C5:3.5 A4:.5 G4 | F#4 A4 C5 E5:1 D5:.5 C5 A4 | D5:3")
BUMBLE_RUN = M("E5:.25 D#5 D5 C#5 D5 C#5 C5 B4 C5 B4 A#4 A4 G#4 G4 F#4 F4")
BUMBLE_A = M("E4:.25 D#4 D4 C#4 C4 F4 E4 D#4 E4 D#4 D4 C#4 C4 C#4 D4 D#4")
BUMBLE_B = M("A4:.25 G#4 G4 F#4 F4 Bb4 A4 G#4 A4 G#4 G4 F#4 F4 F#4 G4 G#4")
WEASEL_1 = M("G3:.5 C4:1 C4:.5 D4:1 D4:.5 E4 G4 E4 C4:1")
WEASEL_2 = M("G3:.5 C4:1 C4:.5 D4:1 D4:.5 E4:1.5 C4:1")
WEASEL_POP = M("A4:1.5 D4:1 F4:.5 E4:1.5 C4:1.5")
SAILOR = M("A4:.5 A4:.25 A4 A4:.5 A4:.25 A4 A4:.5 D4 F4 A4 | G4:.5 G4:.25 G4 G4:.5 G4:.25 G4 G4:.5 C4 E4 G4 | "
           "A4:.5 A4:.25 A4 A4:.5 A4:.25 A4 A4:.5 B4 C5 D5 | C5 A4 G4 E4 D4:1 D4:1")
TOCCATA = M("A4:.25 G4 A4:1.75 r:.5 G4:.2 F4 E4 D4 C#4:.7 D4:1.5")
FUGUE = M("A4:.25 G4 A4 F4 A4 E4 A4 D4 A4 C#4 A4 D4 A4 E4 A4 F4")
SWAN = M("E5:2 A4:.5 B4 C5 D5 | E5:1.5 C5:.5 E5:1.5 C5:.5 | E5:1.5 A4:.5 C5 A4 F4 C5 | A4:3 r:1")
OLD_YEAR_A = M("C4:1 | F4:1.5 F4:.5 F4:1 A4 | G4:1.5 F4:.5 G4:1 A4 | F4:1.5 F4:.5 A4:1 C5 | D5:3")
OLD_YEAR_B = M("D5:1 | C5:1.5 A4:.5 A4:1 F4 | G4:1.5 F4:.5 G4:1 A4 | F4:1.5 D4:.5 D4:1 C4 | F4:3")
ELEPHANT_A = M("G4:1 G4:.5 F4 E4:1 E4 | G4:1 G4:.5 F4 E4:1 E4 | G4:.5 G4 G4 A4 G4 F4 E4 F4 | E4:1 D4:3")
ELEPHANT_B = M("F4:1 F4:.5 E4 D4:1 D4 | F4:1 F4:.5 E4 D4:1 D4 | F4:.5 F4 F4 G4 F4 E4 D4 E4 | D4:1 C4:3")

# Written for her: new tunes in the manner of dance hits, which are not free to copy
FROG_A = M("C4:.5 C4:.25 C4 E4:.5 G4 | A4:.5 G4:.25 E4 G4:1 | D4:.5 D4:.25 D4 F4:.5 A4 | G4:.5 F4:.25 D4 E4:1")
FROG_B = M("E4:.25 E4 r E4 G4:.5 E4 | D4:.25 D4 r D4 F4:.5 D4 | C4:.25 C4 r C4 E4:.5 G4 | A4:.25 B4 A4 G4 C5:1")
HORSE_TALK = M("A3:.5 A3 C4:.25 A3 G3:.5 | A3:.5 A3 D4:.25 C4 A3:.5 | A3:.5 A3 E4:.25 D4 C4:.5 | D4:.25 C4 A3 G3 A3:1")
HORSE_RISE = M("E4:.5 E4 E4 E4 | F4 F4 F4 F4 | G4:.25 G4 G4 G4 G4 G4 G4 G4 | A4 A4 A4 A4 A4 A4 A4 A4")
HORSE_DROP = M("A4:.75 E4:.25 G4:.5 E4 | r:.5 C5 A4:1 | A4:.75 E4:.25 G4:.5 D4 | r:.5 E4 A4:1")
SHARK = M("E4:.5 G4 A4:1 | E4:.5 G4 A4:1 | G4:.25 A4 B4 A4 G4:.5 E4 | D4:.5 E4 G4:1")
FRUIT_SAY = M("C4:.5 C4 E4:.25 D4 C4:.5")
FRUIT_DANCE = M("G4:.5 G4:.25 A4 G4:.5 E4 | C4:.5 E4:.25 G4 E4:1 | F4:.5 F4:.25 G4 F4:.5 D4 | B3:.5 D4:.25 F4 E4:1")
PARTY_A = M("D5:1 C5:.25 Bb4 A4 Bb4 | C5:.5 Bb4:.25 A4 G4:.5 F#4 | G4:.25 A4 Bb4 A4 G4:.5 F#4 | Eb4:.5 F#4:.25 Eb4 D4:1")
PARTY_B = M("A4:.5 A4 Bb4:.25 A4 G4 F#4 | G4:.5 G4 A4:.25 G4 F#4 Eb4 | F#4:.5 G4 A4 Bb4 | A4:2")
HELLO_A = M("G4:.5 B4 D5:1 | B4:.5 A4 G4:1 | A4:.5 C5 E5:1 | D5:.5 C5 B4:1")
HELLO_B = M("E5:.5 D5 B4 G4 | A4:.5 B4 C5:1 | D5:.5 C5 A4 F#4 | G4:2")
METAL_A = M("E4:.5 E4 G4 E4 | A4 G4 E4:1 | E4:.5 E4 G4 B4 | A4:.25 G4 F#4 G4 E4:1")
TECHNO_A = M("A3:.25 A3 r A3 C4:.5 A3 | E4:.25 E4 r D4 C4:.5 A3 | A3:.25 A3 r A3 C4:.5 D4 | E4:.25 G4 E4 D4 A3:1")
YODEL_A = M("C4:1 E4 G4 | C5:2 G4:1 | D4:1 F4 B4 | D5:2 G4:1")
YODEL_B = M("G4:.5 E5 C5 G4 E4 G4 | F4 D5 B4 G4 F4 G4 | E4 C5 G4 E4 C4 E4 | D4:1 G4:2")
HEN = M("G4:.25 G4 G4 G4 C5:1 | G4:.25 G4 G4 G4 D5:1 | E5:.5 D5 C5 B4 | A4:.25 B4 C5 A4 G4:1")
