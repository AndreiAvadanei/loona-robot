# Multilingual Wake-Up Calls & Supported Languages (36 Full Packs + 75+ Spoken)

Loona's microphone DSP (TH1520) runs a 39-phoneme CMU ARPABET keyword spotter (`1.1.26.MII.th1520`).
Whenever you pick a default language (or add custom wake phrases) in the Web App, `loona-intentd` sends the active phonetic wake-up phrases live to `loona-hald` over UART (`SetWorkParam` `0x0134`, up to 480 bytes in RAM — **zero flash writes**), and reapplies them automatically on boot and across `SLEEP` / `GROUND` transitions.

## Universal English Wake-Up Calls (Always Active on Every Language)

Regardless of which language you select (including all 36 full packs and all 75+ TinyASR/cloud languages), English wake-up calls **always remain active first**:

| Wake-Up Call | TH1520 ARPABET Phonemes | Threshold Offset |
| :--- | :--- | :---: |
| **Hello Loona** | `hh ah l ow l uw n ah` | `+0.00` |
| **Hello Loona (EU)** | `hh eh l ow l uw n ah` | `+0.00` |
| **Hey Loona** | `hh ey l uw n ah` | `-0.05` |

## Complete Table of Phonetic Wake-Up Calls (All 36 Full Language Packs)

Every row below includes the 3 universal English entries above (`Hello Loona`, `Hello Loona (EU)`, `Hey Loona`) **plus** the native wake-up calls for that language. Native greetings whose pronunciation is identical to an active English anchor (e.g. Swedish *Hej Loona* = `hh ey l uw n ah`, Hungarian *Helló Loona* = `hh eh l ow l uw n ah`) share that slot automatically to save DSP budget.

| # | Code | Language | Native Wake-Up Calls (+ Universal *Hello / Hey Loona*) | TH1520 ARPABET Phonemes | Active Phrases (UART Budget) | Offline TTS (Supertonic 3) | Offline STT (TinyASR) |
| :---: | :---: | :--- | :--- | :--- | :---: | :---: | :--- |
| 1 | `ro` | Romanian (Română) | **Bună Loona**<br>**Salut Loona**<br>**Salut Loona (soft)** | `b uw n ah l uw n ah`<br>`s aa l uw t l uw n ah`<br>`s ah l uw t l uw n ah` | 6 (190/480 B) | Yes (`ro`) | `ro-romgleza-v1`, `ro-sq` |
| 2 | `en` | English (English) | **Hi Loona**<br>**Okay Loona** | `hh ay l uw n ah`<br>`ow k ey l uw n ah` | 5 (152/480 B) | Yes (`en`) | `en-es-it-pt`, `ro-romgleza-v1`, `en-ru-uk` |
| 3 | `pl` | Polish (Polski) | **Cześć Loona**<br>**Cześć Loona (soft)**<br>**Cześć Luna** | `ch eh sh ch l uw n ah`<br>`ch eh s ch l uw n ah`<br>`ch eh sh l uw n ah` | 6 (188/480 B) | Yes (`pl`) | `pl-cs-sk` |
| 4 | `de` | German (Deutsch) | **Hallo Loona**<br>**Hi Loona** | `hh aa l ow l uw n ah`<br>`hh ay l uw n ah` | 5 (155/480 B) | Yes (`de`) | `fr-de` |
| 5 | `fr` | French (Français) | **Salut Loona**<br>**Coucou Loona**<br>**Bonjour Loona** | `s aa l uw l uw n ah`<br>`k uw k uw l uw n ah`<br>`b ao n zh uw r l uw n ah` | 6 (191/480 B) | Yes (`fr`) | `fr-de` |
| 6 | `es` | Spanish (Español) | **Hola Loona**<br>**Oye Loona** | `ow l ah l uw n ah`<br>`ow y eh l uw n ah` | 5 (154/480 B) | Yes (`es`) | `en-es-it-pt` |
| 7 | `it` | Italian (Italiano) | **Ciao Loona**<br>**Ehi Loona** | `ch aw l uw n ah`<br>`eh iy l uw n ah` | 5 (150/480 B) | Yes (`it`) | `en-es-it-pt` |
| 8 | `pt` | Portuguese (Português) | **Olá Loona**<br>**Oi Loona** | `ow l aa l uw n ah`<br>`oy l uw n ah` | 5 (149/480 B) | Yes (`pt`) | `en-es-it-pt` |
| 9 | `nl` | Dutch (Nederlands) | **Hallo Loona**<br>**Hoi Loona** | `hh aa l ow l uw n ah`<br>`hh oy l uw n ah` | 5 (155/480 B) | Yes (`nl`) | `nl-sv-no-da-is-af` |
| 10 | `uk` | Ukrainian (Українська) | **Привіт Луна**<br>Гей Луна *(via Hey Loona)* | `p r iy v iy t l uw n ah`<br>`hh ey l uw n ah` *(shared)* | 4 (134/480 B) | Yes (`uk`) | `en-ru-uk` |
| 11 | `ja` | Japanese (日本語) | **ねえルーナ**<br>**ハロールーナ**<br>**ルーナちゃん** | `n eh l uw n ah`<br>`hh aa r ow r uw n ah`<br>`r uw n ah ch aa n` | 6 (180/480 B) | Yes (`ja`) | `ja` |
| 12 | `ko` | Korean (한국어) | **안녕 루나**<br>**루나야** | `aa n y ah ng l uw n ah`<br>`l uw n ah y aa` | 5 (156/480 B) | Yes (`ko`) | `ko` |
| 13 | `zh` | Chinese (中文) | **你好露娜**<br>**嗨露娜** | `n iy hh aw l uw n ah`<br>`hh ay l uw n ah` | 5 (155/480 B) | Cloud (`eleven_v3` / `flash_v2_5`) | `zh` |
| 14 | `ru` | Russian (Русский) | **Привет Луна**<br>**Привет Луна (alt)** | `p r iy v y eh t l uw n ah`<br>`p r iy v eh t l uw n ah` | 5 (168/480 B) | Yes (`ru`) | `en-ru-uk` |
| 15 | `tr` | Turkish (Türkçe) | **Merhaba Loona**<br>**Selam Loona** | `m eh r hh aa b aa l uw n ah`<br>`s eh l aa m l uw n ah` | 5 (168/480 B) | Yes (`tr`) | `tr-az` |
| 16 | `ar` | Arabic (العربية) | **مرحبا لونا**<br>**أهلا لونا** | `m aa r hh aa b aa l uw n ah`<br>`aa hh l aa n l uw n ah` | 5 (169/480 B) | Yes (`ar`) | `ar` |
| 17 | `sv` | Swedish (Svenska) | Hej Loona *(via Hey Loona)*<br>**Hallå Loona** | `hh ey l uw n ah` *(shared)*<br>`hh aa l ow l uw n ah` | 4 (131/480 B) | Yes (`sv`) | `nl-sv-no-da-is-af` |
| 18 | `el` | Greek (Ελληνικά) | **Γεια σου Λούνα**<br>**Γεια Λούνα** | `y aa s uw l uw n ah`<br>`y aa l uw n ah` | 5 (153/480 B) | Yes (`el`) | `el` |
| 19 | `hr` | Croatian (Hrvatski) | **Bok Loona**<br>**Zdravo Loona** | `b ao k l uw n ah`<br>`z d r aa v ow l uw n ah` | 5 (159/480 B) | Yes (`hr`) | `bg-sr-hr-bs-sl-mk` |
| 20 | `sl` | Slovenian (Slovenščina) | **Živjo Loona**<br>**Zdravo Loona** | `zh iy v y ow l uw n ah`<br>`z d r aa v ow l uw n ah` | 5 (165/480 B) | Yes (`sl`) | `bg-sr-hr-bs-sl-mk` |
| 21 | `he` | Hebrew (עברית) | **שלום לונה**<br>**היי לונה** | `sh aa l ow m l uw n ah`<br>`hh ay l uw n ah` | 5 (157/480 B) | Cloud (`eleven_v3` / `flash_v2_5`) | `he` |
| 22 | `cs` | Czech (Čeština) | **Ahoj Loona**<br>**Čau Loona** | `aa hh oy l uw n ah`<br>`ch aw l uw n ah` | 5 (153/480 B) | Yes (`cs`) | `pl-cs-sk` |
| 23 | `sk` | Slovak (Slovenčina) | **Ahoj Loona**<br>**Čau Loona** | `aa hh oy l uw n ah`<br>`ch aw l uw n ah` | 5 (153/480 B) | Yes (`sk`) | `pl-cs-sk` |
| 24 | `hu` | Hungarian (Magyar) | **Szia Loona**<br>Helló Loona *(via Hello Loona (EU))* | `s iy aa l uw n ah`<br>`hh eh l ow l uw n ah` *(shared)* | 4 (128/480 B) | Yes (`hu`) | `hu-fi-et` |
| 25 | `bg` | Bulgarian (Български) | **Здравей Луна**<br>**Привет Луна** | `z d r aa v ey l uw n ah`<br>`p r iy v eh t l uw n ah` | 5 (166/480 B) | Yes (`bg`) | `bg-sr-hr-bs-sl-mk` |
| 26 | `da` | Danish (Dansk) | **Hej Loona**<br>**Hallo Loona** | `hh ay l uw n ah`<br>`hh aa l ow l uw n ah` | 5 (155/480 B) | Yes (`da`) | `nl-sv-no-da-is-af` |
| 27 | `fi` | Finnish (Suomi) | **Moi Loona**<br>Hei Loona *(via Hey Loona)* | `m oy l uw n ah`<br>`hh ey l uw n ah` *(shared)* | 4 (125/480 B) | Yes (`fi`) | `hu-fi-et` |
| 28 | `nb` | Norwegian (Norsk) | **Hei Loona**<br>**Hallo Loona** | `hh ay l uw n ah`<br>`hh aa l ow l uw n ah` | 5 (155/480 B) | Cloud (`eleven_v3` / `flash_v2_5`) | `nl-sv-no-da-is-af` |
| 29 | `hi` | Hindi (हिन्दी) | **नमस्ते लूना**<br>हेलो लूना *(via Hello Loona (EU))* | `n ah m ah s t ey l uw n ah`<br>`hh eh l ow l uw n ah` *(shared)* | 4 (137/480 B) | Yes (`hi`) | `hi-mr-ur` |
| 30 | `id` | Indonesian (Bahasa Indonesia) | **Halo Loona**<br>**Hai Loona** | `hh aa l ow l uw n ah`<br>`hh ay l uw n ah` | 5 (155/480 B) | Yes (`id`) | `id-ms` |
| 31 | `vi` | Vietnamese (Tiếng Việt) | **Xin chào Loona**<br>**Chào Loona** | `s iy n ch aw l uw n ah`<br>`ch aw l uw n ah` | 5 (157/480 B) | Yes (`vi`) | `vi` |
| 32 | `th` | Thai (ไทย) | **สวัสดี ลูน่า**<br>**หวัดดี ลูน่า** | `s ah w aa d iy l uw n ah`<br>`w aa d iy l uw n ah` | 5 (163/480 B) | Cloud (`eleven_v3` / `flash_v2_5`) | `th-lo` |
| 33 | `ms` | Malay (Bahasa Melayu) | Helo Loona *(via Hello Loona (EU))*<br>**Hai Loona** | `hh eh l ow l uw n ah` *(shared)*<br>`hh ay l uw n ah` | 4 (126/480 B) | Cloud (`eleven_v3` / `flash_v2_5`) | `id-ms` |
| 34 | `et` | Estonian (Eesti) | **Tere Loona**<br>**Tsau Loona** | `t eh r eh l uw n ah`<br>`ch aw l uw n ah` | 5 (154/480 B) | Yes (`et`) | `hu-fi-et` |
| 35 | `lt` | Lithuanian (Lietuvių) | **Labas Loona**<br>**Sveika Loona** | `l aa b ah s l uw n ah`<br>`s v ey k ah l uw n ah` | 5 (162/480 B) | Yes (`lt`) | `lt-lv` |
| 36 | `lv` | Latvian (Latviešu) | **Sveika Loona**<br>**Čau Loona** | `s v ey k ah l uw n ah`<br>`ch aw l uw n ah` | 5 (156/480 B) | Yes (`lv`) | `lt-lv` |

## Additional Spoken Languages (40 More via TinyASR & Cloud)

Beyond the 36 full UI + NLU packs above, Loona's language registry covers **76 languages total** (all 38 downloadable official TinyASR bundles + ElevenLabs `eleven_flash_v2_5`/`eleven_v3` + `scribe_v2` + Gemini). For languages without dedicated native wake-word entries, the universal English wake-up calls (*Hello Loona* / *Hey Loona*) remain active, and you can add custom phrases anytime.

## Custom Wake-Up Calls & Offline TH1520 Flash Patching

- **Live in the Web App (recommended, zero flash writes):** Open **Settings → Language & Wake-up words**, type any custom phrase (e.g. *Servus Loona*), preview the generated ARPABET phonemes, and click **Save**. It takes effect immediately over UART and persists in `<state_dir>/language_settings.json`.
- **Offline TH1520 Firmware Patcher (optional):** To bake a language's wake-up phrases directly into a TH1520 firmware image:
  ```bash
  python3 third_party/th1520_fw/patch_th1520_multi.py third_party/th1520_fw/1.1.26.MII.th1520 --lang pl -o 1.1.26.MII.pl.th1520
  ```
- **Valid TH1520 Phoneme Inventory (39 CMU ARPABET tokens):** `aa ae ah ao aw ay b ch d dh eh er ey f g hh ih iy jh k l m n ng ow oy p r s sh t th uh uw v w y z zh`.
