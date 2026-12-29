# Appendix C — Flutter Bridge Method Coverage

## 1. `FlutterMessageChannelManager` Field → Channel String Map

From `<init>()` bytecode. Field names are Java fields; channel strings are the actual strings used by Flutter methods/routes.

| Java field | String |
|---|---|
| `dailyRoute` | `/router/daily` |
| `eatRoute` | `/router/eat` |
| `featherRoute` | `/router/feather` |
| `magicRoute` | `/router/magic` |
| `dangongRoute` | `/router/slingshot` |
| `aitalk_guide_skip` | `aitalk_guide_skip` |
| `back_pop` | `back_pop` |
| `backStateMethodName` | `backState` |
| `byteMessageCodec` | `BinaryCodec` |
| `bindLoona` | `bindLoona` |
| `canEnter` | `can_enter` |
| `backStateName` | `canBack` |
| `canEnterGame` | `canEnterGame` |
| `changeLoonaLanguage` | `changeLoonaLanguage` |
| `eventMessageCodec` | `com.loona.MethodChannel` |
| `enterAiTalk` | `enterAiTalk` |
| `enterTaskDetail` | `enterTaskDetail` |
| `eventData` | `eventData` |
| `eventTracking` | `eventTracking` |
| `flutterSetLayer` | `flutterSetLayer` |
| `getBullets` | `getBullets` |
| `getCommonInitState` | `getCommonInitState` |
| `getFaces` | `getFaces` |
| `getGPTAuthorized` | `getGPTAuthorized` |
| `getGrowthModel` | `getGrowthModel` |
| `getHistory` | `getHistory` |
| `getIATalkGuideTargetPos` | `getIATalkGuideTargetPos` |
| `getInProgress` | `getInProgress` |
| `getLastweek` | `getLastweek` |
| `getLeftRightSpace` | `getLeftRightSpace` |
| `getLockTaskList` | `getLockTaskList` |
| `getLoonaMode` | `getLoonaMode` |
| `getLoonas` | `getLoonas` |
| `getPostDataWithDic` | `getPostDataWithDic` |
| `getServerInfo` | `getServerInfo` |
| `getUpdateInfo` | `getUpdateInfo` |
| `guideMethodName` | `guide` |
| `guideName` | `isGuide` |
| `jsonMessageCodec` | `JSONMessageCodec` |
| `jumpDrawPathVC` | `jumpDrawPathVC` |
| `plusLoction` | `loona_location` |
| `loonaModeChange` | `loonaModeChange` |
| `loonaUpdateState` | `loonaUpdateState` |
| `messageType` | `messageType` |
| `muteAudio` | `muteAudio` |
| `methodName` | `navPop` |
| `backSuccess` | `navPopCallback` |
| `jumpOneRoute` | `navPush` |
| `openConnectLoona` | `openConnectLoona` |
| `openUrl` | `openUrl` |
| `receiveHeartOSInfo` | `receiveHeartOSInfo` |
| `receiveSlaveHeartOSInfo` | `receiveSlaveHeartOSInfo` |
| `rechargePathData` | `rechargePathData` |
| `reconnect` | `reconnect` |
| `routeNameTag` | `routeName` |
| `sendEventShow` | `sendEventShow` |
| `sendLoonaBattery` | `sendLoonaBattery` |
| `sendLoonaGuide` | `sendLoonaGuide` |
| `sendLoonaOsState` | `sendLoonaOS` |
| `sendLoonaState` | `sendLoonaState` |
| `sendRechargeShow` | `sendRechargeShow` |
| `setActionTypeDic` | `setActionTypeDic` |
| `setGPTAuthorized` | `setGPTAuthorized` |
| `setGrowthModel` | `setGrowthModel` |
| `setInteractLoona` | `setInteractLoona` |
| `locale` | `setLocalLanguage` |
| `setSkin` | `setSkin` |
| `showTabUi` | `showTabUi` |
| `takePhoto` | `takePhoto` |
| `tap_event` | `tap_event` |
| `tap_loona` | `tap_loona` |
| `tapRecharge` | `tap_recharge` |
| `taskPlayAudio` | `taskPlayAudio` |
| `updateBullets` | `updateBullets` |
| `updateNickName` | `updateNickName` |
| `upLoadLockId` | `upLoadLockId` |
| `uploadScore` | `uploadScore` |
| `user_loona_stata` | `user_loona_stata` |

## 2. Listener Implementations and Observed Method Coverage

The method-channel getter names below correspond to Java fields in `FlutterMessageChannelManager` (e.g., getter `Back_pop` reads field `back_pop`, whose string is `back_pop`). “Raw byte forward” means the class’s `byteMessageChannel` invokes `CommDataFactory.sendByteBufferCommand(..., 1)`.

| Listener class | Raw byte forward | Method-channel field getters observed | Notable const strings |
|---|---:|---|---|
| `TranslucentFlutterActivity$initView$1` | yes | `Back_pop`, `GetCommonInitState`, `GetUpdateInfo`, `Reconnect` | `CRFileHost`, `is_update`, `skin`, `update_desc`, `version` |
| `BullfightActivity$initView$1` | yes | `Back_pop`, `CanEnterGame`, `GetCommonInitState`, `GetHistory`, `GetInProgress`, `GetLastweek`, `GetLoonaMode`, `GetServerInfo`, `UploadScore` | `cos_server`, `loonaMode`, `null cannot be cast to non-null type kotlin.collections.MutableMap<kotlin.String, kotlin.Any>`, `skin` |
| `NewFishingActivity$initView$1` | yes | `Back_pop`, `CanEnterGame`, `GetCommonInitState`, `GetLoonaMode`, `GetPostDataWithDic` | `apiUrl`, `isLoading`, `loonaMode`, `parameters`, `skin` |
| `GameBallActivity$initView$1` | yes | `Back_pop`, `CanEnterGame`, `GetCommonInitState`, `GetLoonaMode` | `cos_server`, `hhhhhhhhhhhhhhhhhhhhhhh`, `loonaMode`, `skin` |
| `LaserTrackActivity$initView$1` | yes | `Back_pop`, `CanEnterGame`, `GetCommonInitState`, `GetLoonaMode` | `hhhhhhhhhhhhhhhhhhhhhhh`, `loonaMode`, `skin` |
| `ThugActivity$initView$1` | yes | `Back_pop`, `CanEnterGame`, `GetCommonInitState`, `GetLoonaMode` | `hhhhhhhhhhhhhhhhhhhhhhh`, `loonaMode`, `skin` |
| `VideoControlIntranetActivity$initView$1` | yes | `Back_pop`, `GetCommonInitState`, `Reconnect` | `skin` |
| `NewHelpAndSupportActivity$initView$1` | no | `Back_pop`, `GetCommonInitState`, `GetPostDataWithDic`, `SetActionTypeDic` | `&app_version=`, `&plat=android&issue_plat=`, `&sn=`, `&user_id=`, `?lan=`, `android.intent.action.VIEW`, `apiUrl`, `appChannel`, `cos_server`, `e.message==`, `feishu_link`, `isLoading`, `lrSpace`, `null cannot be cast to non-null type kotlin.Int`, `null cannot be cast to non-null type kotlin.String`, `parameters`, `pro_id`, `skin`, `title`, `type`, `url`, `webUrl` |
| `AiTakeGuideActivity$initView$1` | yes | `Aitalk_guide_skip`, `Back_pop`, `GetCommonInitState`, `GetIATalkGuideTargetPos`, `GetPostDataWithDic` | `apiUrl`, `h`, `isLoading`, `parameters`, `skin`, `voice_language`, `w`, `x`, `y` |
| `LoonasActivity$initView$1` | yes | `Back_pop`, `BindLoona`, `GetCommonInitState`, `GetLoonaMode`, `GetLoonas`, `OpenConnectLoona`, `SetInteractLoona`, `UpdateNickName` | `1`, `2`, `act_type`, `cos_server`, `loonaMode`, `robot_num_one`, `robot_num_two`, `skin`, `slave_sn`, `voice_language` |
| `VoiceCommandActivity$initView$1` | yes | `Back_pop`, `GetCommonInitState`, `GetPostDataWithDic`, `OpenConnectLoona`, `SetActionTypeDic` | `apiUrl`, `cos_server`, `isLoading`, `language`, `loona_connect`, `mark`, `parameters`, `skin`, `voice_language` |
| `HomeFragment$initView$1` | no | `GetCommonInitState`, `GetLeftRightSpace`, `TapRecharge`, `Tap_event`, `Tap_loona` | `clickRobotJumpInnerWord   messageChannel`, `lrSpace`, `skin` |
| `QuestFragment$initView$1` | yes | `CanEnter`, `CanEnterGame`, `EnterAiTalk`, `EventData`, `GetCommonInitState`, `GetGPTAuthorized`, `GetLeftRightSpace`, `GetLockTaskList`, `GetLoonaMode`, `GetPostDataWithDic`, `GetServerInfo`, `MuteAudio`, `SetActionTypeDic`, `SetGPTAuthorized`, `ShowTabUi`, `TaskPlayAudio`, `UpLoadLockId`, `User_loona_stata` | `apiUrl`, `cos_server`, `enter`, `id`, `image_text`, `image_text_chat`, `isLanPop`, `isLoading`, `isShow`, `language`, `lock_id`, `loonaMode`, `lrSpace`, `mark`, `null cannot be cast to non-null type com.keyitech.cutedogbot.home.activity.MainActivity2`, `null cannot be cast to non-null type kotlin.Boolean`, `null cannot be cast to non-null type kotlin.Int`, `open`, `parameters`, `skin`, `state`, `type`, `voice_language`, `当前获取到的数据+` |
| `AnswerBookFragment$initMessageFlutter$2` | yes | `BackSuccess`, `GetCommonInitState` | `skin` |
| `DanGongFragment$initMessageFlutter$2` | yes | `BackSuccess`, `FlutterSetLayer`, `GetBullets`, `GetCommonInitState`, `GuideMethodName`, `GuideName`, `UpdateBullets` | `    dataList==`, `dangongData==`, `data`, `show`, `skin`, `updateBulletData==` |
| `FeedFragment$initMessageFlutter$2` | yes | `BackStateMethodName`, `BackStateName`, `BackSuccess`, `EventTracking`, `GetCommonInitState`, `GuideMethodName`, `GuideName` | `skin` |
| `MagicFragment$initMessageFlutter$2` | yes | `BackStateMethodName`, `BackStateName`, `BackSuccess`, `GetCommonInitState`, `GuideMethodName`, `GuideName` | `skin`, `收到魔法引导命令` |
| `TickleFragment$initMessageFlutter$2` | yes | `BackSuccess`, `GetCommonInitState` | `skin` |
| `AutoRechargeActivity$initView$1` | yes | `GetCommonInitState`, `JumpDrawPathVC`, `RechargePathData` | `path_list`, `skin` |
| `FaceHomeActivity$initView$1` | yes | `Back_pop`, `GetCommonInitState`, `GetFaces` | `    dataList==`, `face_array`, `loonaSystemData==`, `skin` |
| `RunPathPlanningActivity$initView$1` | yes | `GetCommonInitState` | `skin` |
