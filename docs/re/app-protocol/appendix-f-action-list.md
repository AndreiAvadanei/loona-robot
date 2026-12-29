# Appendix F — Live EU Action Library (`api/v1/Action/actionList`)

Fetched read-only from `https://euloona.keyirobot.cn` on 2026-12-23 using the existing EU account session. Sanitized raw response: `cloud_samples/history/action_list.json`. This catalog is server/skin/version-dependent; re-query the endpoint for the current list.

Execute an entry with command `100900` payload `I32(102) || I32(act_index)` (or the remote-control equivalent over KVS/Agora). `act_index` is the value sent; in this snapshot it equals `action_id` for every entry. `rsp_name` is the firmware response/action identifier; `act_time` is the catalog timing field (0 for newest entries, otherwise integer).

## Types

| act_type | English category | count |
|---:|---|---:|
| 0 | All | 0 |
| 1 | Interact | 10 |
| 2 | Act | 16 |
| 3 | Emotion | 19 |

## Actions

| act_index | action_id | act_type | English title | rsp_name | act_time | picture path | video path |
|---:|---:|---|---|---|---:|---|---|
| 1 | 1 | 1 (Interact) | Sniff | `Cr_smell` | 15 | public/action/img/av_action_1.png | public/action/video/CW3fEALf7ywQw91bcsIExBc7Y4.mp4 |
| 2 | 2 | 1 (Interact) | Push | `Cr_mini_obstacle` | 8 | public/action/img/av_action_2.png | public/action/video/3qAatnJSaN8jN3T73ekmSKoMno.mp4 |
| 3 | 3 | 1 (Interact) | Say hi | `Cr_douer` | 7 | public/action/img/av_action_13.png | public/action/video/M4zvnHra7IZ4av1suzgfAvtzAc.mp4 |
| 4 | 4 | 1 (Interact) | Knock | `Cr_s_hand` | 17 | public/action/img/av_action_5.png | public/action/video/nK3xClL3xrNKyfmZeWs55tbHSR.mp4 |
| 5 | 5 | 1 (Interact) | Be hit | `Cr_qigong` | 20 | public/action/img/av_action_6.png | public/action/video/54kUBe1QFCkMMZZRY6Qr67yXvt.mp4 |
| 6 | 6 | 1 (Interact) | Coquetry | `Cr_headdown` | 8 | public/action/img/av_action_4.png | public/action/video/u5q6NzP3IOO8qs7tpSBH25fWsY.mp4 |
| 7 | 7 | 1 (Interact) | Fist-bump | `Cr_highfive` | 9 | public/action/img/av_action_8.png | public/action/video/dpqwhw4EAL1V13DDkRG6sWyW62.mp4 |
| 8 | 8 | 1 (Interact) | Kiss | `Cr_happy` | 8 | public/action/img/av_action_9.png | public/action/video/M115dYn8pkwUuiZqZqOteAX8ib.mp4 |
| 9 | 9 | 2 (Act) | Fart | `Cr_fart` | 5 | public/action/img/av_action_3.png | public/action/video/s8WpjII99FzMeigBFpHAoBvSEp.mp4 |
| 10 | 10 | 2 (Act) | Enjoy | `Cr_touchhead` | 3 | public/action/img/av_action_7.png | public/action/video/1bHQNe9tSw2UJG5fFS4KkjDp8U.mp4 |
| 11 | 11 | 2 (Act) | Circle | `Cr_turn` | 8 | public/action/img/av_action_10.png | public/action/video/mm5ciuZUA47r46TxTdsvhstG1Z.mp4 |
| 12 | 12 | 2 (Act) | Raise leg | `Cr_leg_right` | 6 | public/action/img/av_action_11.png | public/action/video/OwVX5wSnnWmOZ8BcVpi6pBEJhm.mp4 |
| 13 | 13 | 2 (Act) | Cute pose | `Cr_pose` | 6 | public/action/img/av_action_12.png | public/action/video/BdNoHpBjAdGz7oaPZGPDuB7Wu7.mp4 |
| 14 | 14 | 2 (Act) | Welcome | `Cr_welcome` | 13 | public/action/img/av_action_14.png | public/action/video/s8WshrdkwWgmVRTmlzFltgoW9Y.mp4 |
| 15 | 15 | 2 (Act) | Spy | `Cr_spy` | 13 | public/action/img/av_action_15.png | public/action/video/uYbgc5vsL2hPpfGSQzXfi73kUy.mp4 |
| 16 | 16 | 2 (Act) | Bark | `Cr_bark` | 6 | public/action/img/av_action_16.png | public/action/video/IO3yh2X4jDGHRVkgPOXH52kDFv.mp4 |
| 17 | 17 | 2 (Act) | Sneeze | `Cr_sneeze` | 4 | public/action/img/av_action_17.png | public/action/video/rCMEjtWz2k5JO9Us9j9cKIASnI.mp4 |
| 18 | 18 | 2 (Act) | Bad temper | `Cr_angry` | 7 | public/action/img/av_action_18.png | public/action/video/Sd1Ne7YJ3TlEMe9xZxvjPDKROT.mp4 |
| 19 | 19 | 2 (Act) | Poor | `Cr_leave` | 20 | public/action/img/av_action_19.png | public/action/video/PwZ8qV9WB3zs3TwGDfVvzd8hNX.mp4 |
| 20 | 20 | 2 (Act) | Make face | `Cr_attention` | 20 | public/action/img/av_action_20.png | public/action/video/ntvYKwDyA7MYss8t3udHDK2SoF.mp4 |
| 21 | 21 | 2 (Act) | Say papa | `Cr_papa` | 9 | public/action/img/av_action_21.png | public/action/video/F1s23MgvMAvg8DaYkFDmMjTTLQ.mp4 |
| 22 | 22 | 2 (Act) | Wink | `Cr_wink` | 4 | public/action/img/wClME8V73vhnGXJZY25i9YBbfNodjY73KJ2T.png | public/action/video/sajsypEWBZ9ZYI6rk2mHXrXvRzRPPxKChwiF.mp4 |
| 23 | 23 | 2 (Act) | Scratch ears | `Cr_scratch_ears` | 3 | public/action/img/XqqPUuRmyU3Hk4K44i172GfNHoFZVS5o9hYH.png | public/action/video/hWTYRo8cYLYd3V55k4yskDSwlS.mp4 |
| 24 | 24 | 3 (Emotion) | Shy | `Cr_blush` | 3 | public/action/img/G1atO5hnWxN5PGg5rcfzlPVUTfTSuGAZeKP9.png | public/action/video/OnTgwwTkoIVkyLyz6K3K6WKJG7.mp4 |
| 25 | 25 | 3 (Emotion) | Doubt | `Cr_doubt` | 6 | public/action/img/LskIZ51FJzV6m1T9vUsQGI3Kh8Ag5LLFTpO6.png | public/action/video/PgMLXtDqqnAsdyFRzjPni3Ct95.mp4 |
| 26 | 26 | 3 (Emotion) | Afraid-move back | `Cr_afraid` | 2 | public/action/img/RZLIbts8BIq1mzGWTdpKymM5CihttIqRMjx3.png | public/action/video/FMRrIY5Wm3zfnDibQni2Ra7oY2.mp4 |
| 27 | 27 | 1 (Interact) | Hello | `Cr_say_hi` | 0 | public/action/img/u6fYUU3CpDyYQvXT3nEdMlqIqoUP84iAoAMT.png | public/action/video/zbtEPkt5OqwJMpAbGnED78LhlssT3wrax1rD.mp4 |
| 28 | 28 | 1 (Interact) | Ask for touch | `Cr_ask_For_Touch` | 0 | public/action/img/mykEBg5gmvkkWagpkzhQV7yCvi4rrVwtMfNO.png | public/action/video/uxOvBxIo6hr4apiccMDWklwRfndfIQmw1eBt.mp4 |
| 29 | 29 | 3 (Emotion) | Happy_shy | `Cr_happy_shy` | 0 | public/action/img/9bGxK6ENpbbg1nijkhNbd24MMwK35b8bSmCl.png | public/action/video/w8Qa1qyAjWDcEFL98654lR6WuIMjkyopLEXZ.mp4 |
| 30 | 30 | 3 (Emotion) | Happy_stamp feet | `Cr_happy_feet` | 0 | public/action/img/HvQyMLIsQCIkSASAfcPNbVrx2qGnVkPJLwQ8.png | public/action/video/gM2bxtIA4Hq9ufhcDjBHQGbaFPUbzea2adOI.mp4 |
| 31 | 31 | 3 (Emotion) | Happy_look up | `Cr_happy_look_up` | 0 | public/action/img/6eZzoeiImAf7u34IYrS498UWC8rAtnNO2U2V.png | public/action/video/icG6WvfVqFORM2XUw3yGPbzFueMlcPU2QwHh.mp4 |
| 32 | 32 | 3 (Emotion) | Happy_shake ears | `Cr_happy_ear` | 0 | public/action/img/E34LCWAbafqfa1tJKWBfaB4HFmgRQ2GcI6Co.png | public/action/video/LYyS946LSwyOaDsxVjmMP5Lo1DzYsIuKM59e.mp4 |
| 33 | 33 | 3 (Emotion) | Excited_stamp feet | `Cr_excited_feet` | 0 | public/action/img/hmZLFoH5LQr512slHbCXj7rGKR4mvPF9ODGI.png | public/action/video/qHpBFJ9fCeOsHJyHRIIbxKevpaFVKoqDmJDs.mp4 |
| 34 | 34 | 3 (Emotion) | Excited_expect | `Cr_excited_expect` | 0 | public/action/img/qjYgixec2vhjSkAIh1FP7m5jtZ2fDuIPzZ22.png | public/action/video/4yRtvT9h1BzSwSdizZ3g9zJpdnYbtymXCfGd.mp4 |
| 35 | 35 | 3 (Emotion) | Excited_agree | `Cr_excited_afree` | 0 | public/action/img/mSY5J6isJwHTnMZD2BEwfJDgd21egPR4jQHN.png | public/action/video/9iEBZ4J8F3dD5KaoCEMOay8absX4yNiZ8KoU.mp4 |
| 36 | 36 | 3 (Emotion) | Sad | `Cr_sad` | 0 | public/action/img/JTQ9KQIPm1RGCpssBEji2RqwCug8Cl4x2yw2.png | public/action/video/QHMd5wkzObfjzKaI41JX9advtlpOGElnqDov.mp4 |
| 37 | 37 | 3 (Emotion) | Sad_sign | `Cr_sigh` | 0 | public/action/img/kloqHvpFnGDEt5Ky5vNRXJGTuF7JmFauoS4e.png | public/action/video/pP7nWHeP3EImUN9gWZ4xUZCVEVOcyVDDYeKJ.mp4 |
| 38 | 38 | 3 (Emotion) | Sad_helpless | `Cr_sad_no_idea` | 0 | public/action/img/qEyHxPmTKINAGYeIOZU9bKAJ3Lqrm2y8nIpb.png | public/action/video/7FsbvlS5xOR2KNTTXPWE8s8v4dqieZvbc6Tj.mp4 |
| 39 | 39 | 3 (Emotion) | Angry | `Cr_angry_short` | 0 | public/action/img/fOVCzF5gMs7eiqqp8j1Rd64jW3IkIlEJzL5q.png | public/action/video/3wxyEukBGbKMhNjfzduXi6CoyRnkKOl9nRSk.mp4 |
| 40 | 40 | 3 (Emotion) | Doubt_look up | `Cr_doubt_look_up` | 0 | public/action/img/HFAtsVfhrDfAcLCjuWrg6EjFbcCU9Cjd8HZK.png | public/action/video/D4ADjhmXR8DSSNUKprfJziOvvnB881yOWa8R.mp4 |
| 41 | 41 | 3 (Emotion) | Doubt_move back | `Cr_doubt_back` | 0 | public/action/img/LNGV8DwNDW3I43JMi3ciVdbEqxhjxGVkKykP.png | public/action/video/dPiQgXYiMRyOZ8nh8M5hSsLPIxaQuI5NbyIt.mp4 |
| 42 | 42 | 3 (Emotion) | Scared_move back | `Cr_surprised_back` | 0 | public/action/img/WzQIBN5OSgUeMP27cgOzIYvY4JO5e8QdA2Vw.png | public/action/video/EkzQj59QI32SSm8cHFNYFTHsVxIiC7mzCGVF.mp4 |
| 43 | 43 | 3 (Emotion) | Scared_shocked | `Cr_surprised_shocked` | 0 | public/action/img/HDWfCMKoFe7gMmd5lTV5Q46xMweyZ4pz3IJP.png | public/action/video/jLftx33LFH49PWxscyJcIYY9GADE4sxUogaf.mp4 |
| 44 | 44 | 3 (Emotion) | Afraid-bow | `Cr_afraid_bow` | 0 | public/action/img/nhzKGdZyWT71ZMPKiN8hnfDicbt4pVPM1H7H.png | public/action/video/GJk7StPwXkiqXUhigCYyTSPjy47iDWwmx7FX.mp4 |
| 45 | 45 | 2 (Act) | Struggle | `Cr_struggle` | 0 | public/action/img/6lDl9gy59Di6jjOX7pQ1F342z2YGTeWKD8Ps.png | public/action/video/SIZEFaJJisUxeWQRXasyG9qSKmbJMP6w44qf.mp4 |

Note: the live list contains 45 entries at capture time (`act_type 1` = 10, `act_type 2` = 16, `act_type 3` = 19). Some entries with `rsp_name` beginning `Cr_` clearly map to firmware behavior/emotion animations; exact robot-side behavior and response format are not documented in the APK.
