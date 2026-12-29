# Appendix E — Bundled Voice Intent Catalog (English Snapshot)

Source: `assets/flutter_assets/assets/configs/test_voicecommand.json` in the Android 3.0.1 APK (English snapshot; `test_voicecommand2.json` is the Chinese snapshot). The runtime app may refresh categories/cards from the cloud `POST /api/v1/aitalk/aicard` endpoint (payload keys `opt_lan`, `act_type`, `category`), so exact `skill_id`/`is_lock`/featured ordering can vary by region, language, account, and app release.

Command to execute an intent directly on the robot: `101300` + `I32(2)` + UTF-8 `intent` (see [16-actions-and-career.md](16-actions-and-career.md)). `content` lists recognizable aliases; the `intent` string is the canonical value sent to the robot. `is_lock` is the catalog unlock flag observed in the bundled snapshot (`1`/`2`; blank/None in the snapshot = no lock flag).

## Category 1 — Voice today (`skill_id=4272`, 14 entries)

_Today's Curated Commands_

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 42017 | `Protego` | Helmet | Protego / Helmet | 15205 | 2 | 盔甲 |
| 42015 | `Reducio` | Small | Reducio / Become smaller / Smaller | 15203 | 1 | 变小 |
| 42008 | `Wood` | Wood | Fly stick / Nunchakus / Wood | 15196 | 1 | 木 |
| 42007 | `Lightning` | Thunder | Lightning strikes / Thunderstorm / Lightning / Electricity | 15195 | 1 | 电 |
| 42006 | `Fire` | Fire | Flame / Fireworks | 15194 | 1 | 火 |
| 42005 | `Wind` | Wind | Wind blowing / Tornado / Blow | 15193 | 1 | 风 |
| 42003 | `Snow` | Snow | It's snowing / It's snowing heavily / Snowstorm / Have you ever seen snow? | 15190 | 1 |  |
| 43012 | `Dinosaur` | Dinosaur | Become a dinosaur / Act like a dinosaur / Have you ever seen a dinosaur before? / Dinosaur | 15222 | 1 | 恐龙 |
| 43009 | `Duck` | Duck | Be a duck / Act like a duck / Do you know how a duck quacks? / Duck | 15219 | 1 | 鸭子 |
| 43008 | `Wolf` | Wolf | Be a wolf / Act like a Wolf / What sound does a wolf make / Wolf | 15218 | 1 | 狼 |
| 43007 | `Panda` | Panda | Be a panda / Act like a panda / What does panda eat? / You have stayed up late | 15217 | 1 | 熊猫 |
| 43006 | `Sloth` | Sloth | Act like Flash / Act like a sloth / Sloth Move / Flash Slothmore | 15216 | 1 | 树懒 |
| 43001 | `Cat` | Cat | Act like a cat / Be a cat / What does a cat sound like / Cat | 15211 | 1 | 猫 |
| 47028 | `Makeface` | Make a face | Do you have a mouth? / Where is your mouth? / Stick out your tongue / Do you have a tongue? / Make a face | 15264 | 2 | 做鬼脸 |

## Category 1 — Function set (`skill_id=12`, 7 entries)

_Set Loona's basic functionalities._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 10001 | `GoToCharge` | Go to charge | Go charge / Charging | 15160 |  | 自动回充 |
| 49016 | `AutoChargeSetting` | Auto-recharge settings | Auto-recharge settings / Reset auto-recharge | 15161 |  | 自动回充设置 |
| 40007 | `TurnDownBrightness` | Set brightness | Set Brightness to 10 / Set Brightness to 20 / Adjust screen to 20 / Adjust the screen brightness to 20 / Set Brightness to 30 / Adjust screen to 30 / Adjust the screen brightness to 30 / Set Brightness to 40 / Adjust screen to 40 / Adjust the screen brightness to 40 / Set Brightness to 50 / Set Brightness to 60 / Adjust screen to 60 / Adjust the screen brightness to 60 / Set Brightness to 70 / Adjust screen to 70 / Adjust the screen brightness to 70 / Set Brightness to 80 / Set Brightness to 90 / Adjust screen to 90 / Adjust the screen brightness to 90 / Set Brightness to 100 / Adjust screen to 100 / Adjust the screen brightness to 100 | 15162 |  | 设置亮度 |
| 40010 | `TurnDowmVolume` | Set volume | Set volume to 10 / Set volume to 20 / Adjust volume to 20 / Adjust the volume to 20 / Set volume to 30 / Adjust volume to 30 / Adjust the volume to 30 / Set volume to 40 / Adjust volume to 40 / Adjust the volume to 40 / Set volume to 50 / Set volume to 60 / Adjust volume to 60 / Adjust the volume to 60 / Set volume to 70 / Adjust volume to 70 / Adjust the volume to 70 / Set volume to 80 / Set volume to 90 / Adjust volume to 90 / Adjust the volume to 90 / Set volume to 100 / Turn volume up / Volume up / Louder / Turn volume down / Keep your voice down / Volume down | 15163 |  | 调整音量 |
| 40011 | `PowerDisplay` | Power display | Power display / Show battery level | 15164 |  | 电量显示 |
| 40012 | `Sleep` | Sleep | Go standby / Sleep mode | 15165 |  | 休眠 |
| 40013 | `PowerOff` | Power off | Shut down | 15166 |  | 关机 |

## Category 1 — Games (`skill_id=13`, 11 entries)

_Let's start a game with Loona._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 46001 | `Games` | Start Game | Let's play games together / What game can you play / Let's play games / Game time | 15238 |  | 开始游戏 |
| 46002 | `Jackpot` | Jackpot | Let's play Jackpot together / Want to play Jackpot / Play jackpot / Jackpot | 15239 |  | 老虎机 |
| 46004 | `TossACoin` | Toss a coin | Play toss a coin / Spin a coin | 15240 |  | 掷硬币 |
| 46005 | `PlayAndGuess` | Play and guess | Play charades / Charades | 15241 |  | 你表演我猜 |
| 46007 | `Gameball` | Gameball | Where is your gameball / Get the gameball back / Find your gameball / Ball | 15242 |  | 游戏球 |
| 46009 | `ShellGame` | Shell game | Play shell game / Shell game | 15243 |  | 贝壳游戏 |
| 46011 | `LaserChase` | Laser chase | Laser chase game / Start laser game / Laser chase / Laser game | 15244 |  | 激光追踪 |
| 46013 | `HandSlap` | Hand slap | Play hand game / Let's play hand / Hand game / Hand slap | 15245 |  | 打手游戏 |
| 46015 | `Bullfight` | Bullfight | Bull game / Bullfight | 15246 |  | 斗牛游戏 |
| 46002 | `Fishing` | Fishing | Fishing game / Catch big fish / Casting the line | 15247 |  | 钓鱼 |
| 46008 | `WhackAMole` | Whack-a-mole | Whack the mole / Whack-a-mole game / Whack-a-mole / Hammer | 15248 |  | 打地鼠 |

## Category 1 — Main interaction (`skill_id=14`, 7 entries)

_Enable Loona to quickly respond to your intentions, follow you, and look at you._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 41007 | `FaceToFace` | Partner Interaction | Go find your friend / Go find your partner / Team up and interact / Where is your partner? | 15182 |  | 伙伴互动 |
| 41001 | `Recognition` | Recognition | Do you know me / Who am I / Look at me / Face Recognition | 15183 |  | 识别 |
| 41002 | `Follow` | Follow | Come and follow / Come home with me | 15184 |  | 跟随 |
| 41003 | `GuardianMode` | Guard mode | Don't go far / Wait for my command at any time | 15185 |  | 守护 |
| 41004 | `Accompany` | Accompany | Accompany mode | 15186 |  | 陪伴 |
| 41005 | `EndAccompany` | End Accompany | Go play by yourself | 15187 |  | 退出陪伴 |
| 41006 | `BeQuiet` | Be quiet | Silent Please / Be quiet / I am on the phone / Leave me alone | 15188 |  | 安静 |

## Category 1 — GPT (`skill_id=15`, 8 entries)

_Chat with Loona._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 49001 | `GPT` | GPT | I have some things I want to share with you. / Is there anything you want to talk about? / We chat for a while. / Chat GPT | 15275 |  | Chat GPT |
| 49002 | `EndGPT` | End chat | Exit chat / I'm done chatting | 15276 |  | 结束对话 |
| 49010 | `TellStory` | Tell story | Do you have any interesting stories / Tell me a story / Tell a story | 15277 |  | 讲故事 |
| 49011 | `Weather` | Weather | How's the weather today for {City}? / Tell me the weather for {City} / Is it going to rain today? / Is it cold today? | 15278 |  | 天气 |
| 49012 | `Count` | Count | What is the sum of 1 and 1 / What is 1 minus 1 | 15279 |  | 算数 |
| 49013 | `Date` | Date | What is the current time? / What is the time now? / What time is it? | 15280 |  | 日期 |
| 49017 | `Imaging` | Drawing | I say, you draw / Drawing | 15281 |  | 画图 |
| 49018 | `Advise` | Giving advice | Open your eyes and look. / What does this pattern mean? / What’s this? / Do I look good? | 15282 |  | 给意见 |

## Category 1 — Pet training (`skill_id=16`, 15 entries)

_Train your Loona._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 40014 | `ComeForward` | Come forward | Go Straight / Move forward | 15167 |  | 前进 |
| 40015 | `BackUp` | Back up | Go back / Back off / Back | 15168 |  | 后退 |
| 40016 | `TurnLeft` | Turn left | Turn Left / Left turn / Watch Left / What's on your left? | 15169 |  | 左转 |
| 40017 | `TurnRight` | Turn right | Turn Right / Right / What's on your right? / 3 O'clock | 15170 |  | 右转 |
| 40018 | `TurnBack` | Turn back | Turn back / Face Back / Watch you back / Who's behind you | 15171 |  | 后转 |
| 40019 | `TakeThis` | Take this | Take this / Let's do this / watch out | 15172 |  | 接招 |
| 40020 | `StandStill` | Stand still | Stand still / Don't move / Stand Straight / Stand up | 15173 |  | 站直 |
| 40021 | `LookDown` | Head down | Look down / Look at the ground / Head down / Look！Money！ | 15174 |  | 低头 |
| 40022 | `LookUp` | Head up | Look up / Look at the sky / Watch the sky / Airplane | 15175 |  | 抬头 |
| 40023 | `TurnAround` | Turn around | Turn around / Spin around / Turn / Move around | 15176 |  | 转圈 |
| 40026 | `RightEar` | Move ear | Show me your ear / Let me see your ear / Move your ear / Where are your ears / See your left ear / Move your left ear / See your right ear / Move your right ear | 15177 |  | 动耳朵 |
| 40029 | `RightHand` | Hand up | Hands up / Raise hands / Wave your hand / Raise legs / Lift left hand / Raise left hand / Left hand / Lift left leg / Lift right hand / Lift right leg / Right hand / Right leg | 15178 |  | 举手 |
| 40030 | `Jump` | Jump | Make a jump / Bounce | 15179 |  | 跳跃 |
| 40032 | `Run` | Run | Run / Let's run / Speed up | 15180 |  | 前冲 |
| 40033 | `Attack` | Attack | Attack Mode / Attack / Protect me | 15181 |  | 攻击 |

## Category 1 — Little interaction (`skill_id=17`, 16 entries)

_Blow a kiss, fart, fist bump, explore, and engage in small interactions with Loona._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 47001 | `LuckyNumber` | Lucky number | My lucky number for today. / Compare the big and the small / Lucky numbers. | 15249 |  | 幸运数字 |
| 47012 | `PlayDead` | Play Dead | Play dead / Biu biu biu / Death | 15250 |  | 装死 |
| 47013 | `Farewell` | Farewell | Im going out / Im going to school / Bye | 15251 |  | 告别 |
| 47014 | `Welcome` | Welcome | Mommy's home / Daddy's home / I'm back | 15252 |  | 迎接 |
| 47015 | `FistBump` | Fist  bump | High five to me / Give me a high five / High five / Yes | 15253 |  | 碰拳 |
| 47016 | `PassGas` | Pass gas | Make a fart / Fart sounds / Pass Gas / Fart | 15254 |  | 放屁 |
| 47017 | `SayHello` | Say hello | How are you / How you doing / Whats' up / Yo | 15255 |  | 打招呼 |
| 47018 | `Kiss` | Kiss | Give me a kiss / I want to kiss you / Kiss me / Mua | 15256 |  | 飞吻 |
| 47019 | `ActCute` | Act cute | Play puppy-dog eyes / Cute face | 15257 |  | 卖萌 |
| 47020 | `Birthday` | Happy birthday | Today is my birthday / Happy Birthday to you! / Happy birthday / Birthday | 15258 |  | 生日快乐 |
| 47021 | `Bee` | Bee | Bee's coming / There is a bee / Fly | 15259 |  | 蜜蜂 |
| 47023 | `BadQuestion` | Ask a Question | Who is the most handsome? / Who is the prettiest one? / How do I look? / Am I beautiful / Who is the dumbest? / Who is the ugliest? / Who is stupid? | 15260 |  | 问问题 |
| 47023 | `Introduce` | Self-Introduction | Give a self-introduction. / Are you a boy or a girl? / What's your name? / Your name? | 15261 |  | 自我介绍 |
| 47025 | `Christmas` | Christmas | Would you like to eat an apple? / Santa Claus / Christmas | 15262 |  | 圣诞节 |
| 47026 | `ChineseNewYear` | New year | Happy Chinese New Year / Happy Lunar New Year / Lunar New Year | 15263 |  | 新年 |
| 47028 | `Makeface` | Make a face | Do you have a mouth? / Where is your mouth? / Stick out your tongue / Do you have a tongue? / Make a face | 15264 |  | 做鬼脸 |

## Category 1 — Animal world (`skill_id=18`, 13 entries)

_Enable Loona to mimic various animals._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 43001 | `Cat` | Cat | Act like a cat / Be a cat / What does a cat sound like / Cat | 15211 |  | 猫 |
| 43002 | `Dog` | Dog | Act like a dog / Learn to bark / What does a dog sound like / Dog | 15212 |  | 狗 |
| 43003 | `Pig` | Pig | Be a pig / Act like a pig / What sound does a pig make / Pig | 15213 |  | 猪 |
| 43004 | `Cow` | Cow | Act like a cow / Learn to moo / What sound does a cow make / Cow | 15214 |  | 牛 |
| 43005 | `Tiger` | Tiger | Be a tiger / Act like a tiger / What sound does a tiger make / Tiger | 15215 |  | 老虎 |
| 43006 | `Sloth` | Sloth | Act like Flash / Act like a sloth / Sloth Move / Flash Slothmore | 15216 |  | 树懒 |
| 43007 | `Panda` | Panda | Be a panda / Act like a panda / What does panda eat? / You have stayed up late | 15217 |  | 熊猫 |
| 43008 | `Wolf` | Wolf | Be a wolf / Act like a Wolf / What sound does a wolf make / Wolf | 15218 |  | 狼 |
| 43009 | `Duck` | Duck | Be a duck / Act like a duck / Do you know how a duck quacks? / Duck | 15219 |  | 鸭子 |
| 43010 | `Chicken` | Chicken | Be a chicken / Act like a chicken / Do you know how a chicken crows? / Chicken | 15220 |  | 鸡 |
| 43011 | `Frog` | Frog | Be a frog / Act like a frog / Do you know how afrog croak ? / Frog | 15221 |  | 青蛙 |
| 43012 | `Dinosaur` | Dinosaur | Become a dinosaur / Act like a dinosaur / Have you ever seen a dinosaur before? / Dinosaur | 15222 |  | 恐龙 |
| 43013 | `Rabbit` | Rabbit | What do rabbits eat / Rabbit | 15223 |  | 兔子 |

## Category 1 — Express (`skill_id=19`, 5 entries)

_Let Loona sing and imitate beatboxing._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 44001 | `Like` | Like | I love you so much / I love you / Love | 15224 |  | 喜欢 |
| 44002 | `Encourage` | Encourage | They should give you oscar / What a genius. / Amazing | 15225 |  | 鼓励 |
| 44003 | `Praise` | Praise | You're so cool. / You look so nice / Cute boy / Best robot | 15226 |  | 赞扬 |
| 44004 | `Dislike` | Dislike | you are not my favourite / I dont love you anymore / I dont want you / I hate you | 15227 |  | 嫌弃 |
| 44005 | `Roast` | Roast | You are stupid / You are dumb / Stupid dog / foolish | 15228 |  | 吐槽 |

## Category 1 — Talent show (`skill_id=20`, 9 entries)

_Singing, dancing, beatboxing, and performing various tasks without limitations._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 45001 | `Show` | Show | Do you have anything to show / What is your best performance / What can you do / Talent show | 15229 |  | 表演 |
| 45002 | `Sing` | Sing | Let's do Karaoke / Can you sing for me / Sing a song / Sing | 15230 |  | 唱歌 |
| 45003 | `BBOX` | BBOX | Need some music / Drop the beat / BBOX | 15231 |  | BBOX |
| 45004 | `Pirate` | Pirate | Hello captain! / Jack Sparrow / Pirate | 15232 |  | 海盗 |
| 45004 | `Cowboy` | Cowboy | Cowboy / Gunsmoke | 15233 |  | 牛仔 |
| 45006 | `Primitive` | Primitive | Ever seen a primitive? / Primitive man | 15234 |  | 原始人 |
| 45007 | `SpecialAgent` | Special Agent | Special Agent / James Bond / 007 | 15235 |  | 特工 |
| 45008 | `BruceLee` | Bruce Lee | Chinese Kong Fu / Bruce Lee | 15236 |  | 李小龙 |
| 45009 | `TheMonkeyKing` | The Monkey King | The Monkey King / Imitate Sun Wukong / Sun Wukong | 15237 |  | 孙悟空 |

## Category 1 — Magic spell (`skill_id=21`, 22 entries)

_Loona's magical world._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 42001 | `Lumos` | Light | Lumos / Twinkle twinkle | 15189 |  | 光 |
| 42003 | `Snow` | Snow | It's snowing / It's snowing heavily / Snowstorm / Have you ever seen snow? | 15190 |  |  |
| 42003 | `Rain` | Rain | It's raining / It's raining heavily / The rain is coming / Is it going to rain | 15191 |  | 雨 |
| 42004 | `Fog` | Fog | Heavy fog | 15192 |  | 雾 |
| 42005 | `Wind` | Wind | Wind blowing / Tornado / Blow | 15193 |  | 风 |
| 42006 | `Fire` | Fire | Flame / Fireworks | 15194 |  | 火 |
| 42007 | `Lightning` | Thunder | Lightning strikes / Thunderstorm / Lightning / Electricity | 15195 |  | 电 |
| 42008 | `Wood` | Wood | Fly stick / Nunchakus / Wood | 15196 |  | 木 |
| 42009 | `Water` | Water | Ocean waves / Into the water / Throw you into the water / Swim | 15197 |  | 水 |
| 42009 | `Earthquake` | Earthquake | Earthquake / The ground is shaking / Shaking | 15198 |  | 地震 |
| 42011 | `Kamehameha` | Kamehameha | Seven Dragon Balls | 15199 |  | 冲击波 |
| 42012 | `Hot` | Hot | High temperature warning / High temperature weather / It's so hot | 15200 |  | 热 |
| 42013 | `Stupefy` | Faint | Stupefy / Faint and fall down | 15201 |  | 昏昏倒地 |
| 42014 | `Enforgio` | Big | Enforgio / Bigger / Big Big Big | 15202 |  | 变大 |
| 42015 | `Reducio` | Small | Reducio / Become smaller / Smaller | 15203 |  | 变小 |
| 42016 | `Densaugeo` | Toothless | Densaugeo / Show your teeth / Lose tooth / Tusk | 15204 |  | 老掉牙 |
| 42017 | `Protego` | Helmet | Protego / Helmet | 15205 |  | 盔甲 |
| 42018 | `Impedimento` | Obstacle | Impedimento / Obstacle | 15206 |  | 障碍重重 |
| 42019 | `Sectumsempra` | Split | Diffindo / Disintegrate / Split | 15207 |  | 四分五裂 |
| 42020 | `Obliviate` | memory loss | Memory loss / Obliviate / Forget | 15208 |  | 一切皆空 |
| 42021 | `Incarcerous` | Binding Seal | Bind Body / Binding Seal / Chains | 15209 |  | 拘束狱印 |
| 42022 | `Immobility` | Bindweave | Soul Solidification Spell / Soul Immobilization / Immobility | 15210 |  | 凝魂禁体 |

## Category 1 — National landmark (`skill_id=22`, 10 entries)

_Explore the iconic buildings of various countries._

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 48001 | `France` | France | What does France have? / Famous sights in France / France's emblem / France | 15265 |  | 法国 |
| 48002 | `Australia` | Australia | Famous sights in Australia / What does Australia have? / Australia's emblem / Australia | 15266 |  | 澳大利亚 |
| 48003 | `China` | China | Famous sights in China / What does Beijing have? / China's emblem / China | 15267 |  | 中国 |
| 48004 | `Egypt` | Egypt | Famous sights in Egypt / What does Egypt have? / Egypt's emblem / Egypt | 15268 |  | 埃及 |
| 48005 | `America` | America | Famous sights in USA / What does USA have? / USA | 15269 |  | 美国 |
| 48006 | `England` | England | Famous sights in UK / What does UK have? / UK's emblem / England | 15270 |  | 英国 |
| 48007 | `Russia` | Russia | Famous sights in Russia / Red Square in Moscow / Russia's emblem / Russia | 15271 |  | 俄罗斯 |
| 48008 | `Japan` | Japan | Famous sights in Japan / What does Japan have? / Japan's emblem / Japan | 15272 |  | 日本 |
| 48009 | `Korea` | Korea | Famous sights in South Korea / What does South Korea have? / South Korea's emblem / South Korea | 15273 |  | 韩国 |
| 48010 | `Italy` | Italy | Famous sights in Italy / What does Italy have? / Italy's emblem / Italy | 15274 |  | 意大利 |

## Category 1 — Language learning (`skill_id=5889`, 3 entries)

_Memorize words and practice speaking_

| intent_id | intent | sub_title | aliases (content) | skill_id | is_lock | zh sub_title |
|---:|---|---|---|---:|---|---|
| 49030 | `LearningLanguage` | Studying languages | I want to learn languages. / I want to learn English. / Learn languages. | 15283 |  | 学语言 |
| 49032 | `LearningWords` | Learn words from pictures | How do you say what's in my hand in English? / How do you say what's in my hand in German? / What's this in English? | 15284 |  | 看图学单词 |
| 49031 | `SituationalDialogues` | Scene dialogue | Practice spoken English / Practice spoken Japanese / Chat in English | 15285 |  | 场景对话 |

---

Total entries: 140 across 13 categories. Unique canonical intents: 126.

Note: some intents intentionally share an `intent_id` across categories/entries in the bundled snapshot (for example `46002` appears for both `Fishing` and `Jackpot`). Treat the canonical `intent` string + category as the reliable key; verify against the live `aicard`/robot before relying on `intent_id`.
