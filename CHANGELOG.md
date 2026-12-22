# Changelog

## 1.2.0

- **Champion Core Builds, Weapon of Destiny, Boots & Full Item Stats Explorer:**
  - **Core 3-item builds:** Displays each champion's top 3 core 3-item build paths (icons, English item names, win rate, and pick rate, noting Top 5% vs All players) in both the Main Window and the compact in-game overlay.
  - **Weapon of Destiny:** Shows the best first legendary item picks for the selected champion with win rate and `+/-pp` delta vs champion average in the Main Window.
  - **Boots comparison:** Highlights the best-performing upgraded boots for each champion in both the Main Window and the in-game overlay.
  - **Interactive Items & Augments Explorer (Main Window):** Added a searchable, sortable stats table right inside the **Items & spells** tab with:
    - Instant **Items / Augments** toggle with live counts;
    - Category filters (**Legendary**, **Boots**, **All holdings** for items; **All**, **Prismatic**, **Gold**, **Silver** for augments);
    - Live name search, **Win rate / Delta / Pick rate / Games** sorting (dropdown + clickable column headers), Data Dragon item icons, and a **Hide low sample** checkbox (enabled by default).
  - **Zero new servers & 100% English:** Powered entirely by the existing `aramhex-data` feed and Data Dragon English item metadata/icons (all 197 referenced items covered), with zero CJK leaks offline or online.

## 1.1.11

- **Recognition reliability & recovery:**
  - Fixed a bug where repeated screen-capture or scan errors inside the recognition loop logged errors forever without clearing stale badges, releasing the screen-capture handle, or surfacing the *"Recognition encountered repeated errors"* warning; the warning now also resets cleanly once capture recovers.
  - Added blank-capture detection on the calibrated fast-scan path (after 5 consecutive black frames) so switching League into exclusive fullscreen mid-game clears stale badges and shows the borderless-window notice immediately instead of silently stopping recognition.
  - Fixed a sticky stat-shard pause where switching directly from a Stat Shard screen to an augment screen could suppress fallback scans for up to 15 seconds.
  - Added bounded prompt retries (up to 3) on stationary card screens when only 1 card is recognised or card frames are visible, so missed titles recover within ~1 second instead of waiting 30 seconds.
  - Rejected duplicate augment IDs in the fast strip reader so a garbled OCR read cannot publish two identical cards or save a bad layout calibration.
- **Data validation, manual updates & English localisation:**
  - Validated downloaded stats tables (`heroes.json`, `hero_augments.json`, and skill bands) before swapping them in so a malformed remote file cannot overwrite working local stats.
  - Clicking **Update** on a new-stats notification now immediately refreshes the live augment matcher, card rarities, champion matcher, and on-screen advice without needing an app restart.
  - New champions and augments downloaded from CommunityDragon now display and match by their English names in champion select, the main window, and tooltips instead of showing numeric placeholders.
  - Removed offline Chinese item-name leaks in *Weapon of Destiny* item hints (showing `Item #<id>` when no English name is available), noted partial recognitions in the recommendation line (e.g. *only 2 of 3 cards recognised*), and pointed the **Help** link at this fork's README.
- **Privacy hardening:**
  - Debug-mode automatic screenshots now re-verify that debug mode is still enabled and League is still the active foreground window at the same coordinates right before capturing.

## 1.1.10

- Added full **4-card augment choice** support (which went live on 17 December):
  - Recognises and badges all 4 cards instead of only 3, and displays a 4th slot in the main window when 4 cards are shown.
  - Stores 3-card and 4-card layouts separately in `calibration.json` so a 4-card game can never overwrite your 3-card calibration and break subsequent games.
  - Alternates between 3-card and 4-card layouts before the first augment in a game, switches immediately on garbled/half-cut titles, and uses a 5-second initial fallback scan so switching between 3-card and 4-card games works right away without restarting the app.
  - Automatically discards legacy off-center 3-of-4 calibrations saved by older versions.
- Fixed false *"Cards are on screen, but no augment could be recognised"* warnings while a Stat Shard / Stat Anvil screen is open.

## 1.1.9

- Fixed a champ-select overlay paint bug where clearing the overlay could raise an error because a local variable shadowed the `win` module.
- Sped up screen capture (~15× faster BGRA→BGR conversion via OpenCV), released the screen-capture buffer when not in game, and moved background stats verification off the UI lock to prevent stutters during updates.
- Added stat-shard screen recognition (e.g. *Tenacity Shard*, *Ability Haste Shard*, *Care Package*) so the app skips unnecessary full-screen scans while a stat-anvil screen is open, plus still-screen caching in champ select / lobby to reduce idle OCR.
- Improved full-screen card-row detection to prefer properly spaced card titles so augment names mentioned in card descriptions cannot crowd out real cards.
- Updated *Weapon of Destiny* (`3081`) item hints to allow multiple items from the same build path without style prefixes and added 2 px width padding so win-rate text is not truncated at 125%/150% DPI scaling.
- Hardened `calibration.json` with atomic writes and two-resolution memory, guarded `config.json` against out-of-range or huge numbers, guarded `rapidfuzz` matcher errors, and added automatic recovery plus a one-time tray notice if the recognition loop hits repeated errors.

## 1.1.8

- Added a **Background** button at the bottom right of the in-game details panel to cycle between **Transparent**, **Semi-transparent**, and **Opaque**, saved automatically so text stays readable over bright map areas.
- Typing in the in-game champion search box (or using its autocomplete dropdown) no longer hides the overlay or drops focus while League is behind it.
- *Weapon of Destiny* item hints now show build styles (`AP`, `AD`, `Tank`, `Support`) for champions whose patch 16.23 recommendations are split by build path.
- Hardened Windows 64-bit window-handle calls, atomic settings saves, and interrupted stats-update recovery.
- Synced the **Start with Windows** checkbox between the tray menu and Settings, and added an error notice if toggling it from the tray fails.

## 1.1.7

- The floating assistant icon now hides when League is not the window in front (for example after Alt-Tab to a browser or chat), the same way the augment badges already did, and comes back as soon as you return to the game or client. Using the assistant's own details panel or champion search does not hide it.

## 1.1.6

- New augments are recognised on the English client as soon as they appear in the stats, without waiting for an app release. The app now uses the English names it downloads from CommunityDragon for any augment its built-in name table lacks, and fetches them right after new stats arrive instead of up to six hours later. Patch 16.22's One Hit Wonder, RISE, Slime Time, Steadfaster Presence, Mystic Guard and Fortified are also added to the built-in table.
- Clicking the in-game assistant icon or its details panel no longer takes keyboard focus away from the game. Upstream found that losing and regaining focus can leave the game frame-locked. The panel takes focus only while you type in the champion search box and hands it back when you pick, press Esc or click back into the game. This ports upstream 1.1.9's fix, without its remote on/off switch.
- No new network hosts, no telemetry and no change to card recognition itself.

## 1.1.5

- Augment badges now hide when another program is in the foreground (for example after Alt-Tab) and come back as soon as the game is focused again. Clicking the assistant's own panel does not hide them.
- Small samples are now labelled as reference only, including the case where all three cards on screen have fewer than 1000 games. Scores, win-rate ranks and the recommended pick are unchanged.
- Summoner spells now include every combination with at least 3% pick rate and 1000 games, sorted by win rate, up to three. When none qualifies, the most-played combination is still shown.
- If the three cards are clearly on screen but nothing can be recognised for a sustained period, the app now says so: one notification and one log line per game. It stays quiet for a single missed read, a short fade, one recognised card, a missing language pack or a game in the background, and it takes no extra screenshots.
- Card recognition retries a transient miss instead of dropping the offer, and a saved card layout that is malformed, outside the screen or overlapping is now rejected instead of being used.
- Bundled stats refreshed: patch 16.21, sample up to 26 October 2026, 5.38 million valid matches.
- No change to the recognition pipeline's resolution handling, no renderer rewrite, no new network hosts and no telemetry of any kind.

## 1.1.4

- Stats downloads stay inside the app's own data folder: a tampered download can no longer place files elsewhere.
- Automatic screenshots now happen only in debug mode; an ordinary run saves none.
- If Windows is missing the text-recognition language pack, the app now says so instead of quietly recognising nothing.
- The portable build's note is English, links this repository and says updates are manual.
- The privacy notes now describe what the app actually stores and sends.

## 1.1.3

- The Windows installer is English throughout: the wizard, the Start Menu folder, both shortcut names, the uninstall entry, and the name shown in Apps & features. All of it was still Chinese, inherited from upstream.
- The installer's publisher and its help/update links point at this repository instead of upstream's.
- The release workflow is English, so future releases no longer publish Chinese titles and notes.

No changes to the application itself.

## 1.1.2

- 修复部分分辨率下三选一认不出卡：现在不管游戏是多少分辨率，识别前都把标题区域缩放到同样的大小（1366×768 这类小分辨率也不再漏认一张）
- 1920×1080 实机验证：三选一三个标签、选英雄识别都正常；4K 同样正常
- 更多详情见 GitHub

## 1.1.1

- 内置 16.21 正式服数据（约 108 万局）
- 新电脑第一次打开就能认出选的英雄
- 召唤师技能：显示出场多的两组，按胜率排
- 三选一识别更稳定
- 修复秒退、对局结束后还显示上一把的英雄
- 修复移动窗口或换分辨率后标签位置不对
- 分段改成娱乐 / 中分 / 前 5%（目前都用全体数据）
- 更多详情见 GitHub

完整更新内容：

- 内置 16.21 正式服数据（约 108 万局）
- 新电脑第一次打开就能认出选的英雄，不用再等头像下载
- 召唤师技能：显示出场多的两组，按胜率排
- 三选一识别更稳定
- 修复秒退后再进，还显示上一把的英雄
- 修复对局结束后，还显示上一局的英雄和推荐
- 修复移动窗口或换分辨率后，标签位置不对
- 进游戏后才打开助手时，会提示手动选择英雄；搜索框加了确认按钮
- 五杀乐队的卡写明强化哪个技能，并显示这个英雄选 Q/W/E/R 的胜率
- 新海克斯样本少时，显示全英雄胜率和本英雄局数
- 大厅里的助手图标挪到头像右边
- 录屏、直播可以显示浮窗
- 分段改成娱乐 / 中分 / 前 5%（样本还少，目前各分段都用全体数据）
- 小屏幕或高缩放时，主界面能完整显示
- 设置页更简洁，新增「帮助改善软件」开关

## 1.1.0

- 适配海斗 4.0
- 修复掉帧
- 支持外服
- 修复深色模式
- 修复缩放问题，标签可自选在卡片下方
- 修复退出问题

## 1.0.0

- 第一个正式版本。
- 选英雄时自动识别你和队友的英雄，显示胜率和评级。
- 海克斯三选一时，给出这个英雄拿每个海克斯的胜率和排名，推荐选哪个。
- 显示官方出装（多套）和加点。
- 可以切换娱乐、中分、高分、顶尖局的数据。
- 设置里可以查自己的水平（区内前百分之几），自动选对应分段。
