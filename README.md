<p align="center">
  <img src="https://raw.githubusercontent.com/08Robfin/dashhub-gameshelf/5b1baccd7963883c8c74b78da712b587a4341408/logo.svg" alt="GameShelf" width="96" height="96">
</p>

<h1 align="center">GameShelf for DashHub</h1>

Browse installed Steam, Epic Games, Xbox and custom Windows games from one [DashHub](https://github.com/alexistb2904/DashHub) widget. Tap a cover to open the game page or launch directly from your deck.

**Windows · DashHub 0.4.3 or later · MIT**

## Install from GitHub

1. [Download the source ZIP](https://github.com/08Robfin/dashhub-gameshelf/archive/refs/heads/main.zip) and extract it.
2. Exit DashHub completely. Rename the extracted folder containing `plugin.py` from `dashhub-gameshelf-main` to `gameshelf`.
3. Move that folder into `%APPDATA%\com.dashhub.desktop\extensions`. Check that `extensions\gameshelf\plugin.py` exists.
4. Restart DashHub, enable **GameShelf** under **Extensions** and add **GameShelf library** to your deck.

To update, replace the existing `gameshelf` folder while DashHub is closed. You can keep the original Steam extension for its friends widget.

## Widget settings

Choose **Grid** or **Shelf**, then adjust **Game size (%)** from 75 to 250. The default of 100 keeps DashHub’s automatic layout. Shelf covers are limited by the widget height.

Filter by platform or choose individual games. **Last played** uses existing Steam and Epic dates, with undated games listed alphabetically at the end. You can also sort alphabetically, by largest install size or manually in selection order. The widget shows up to 100 games by default and refreshes about once a minute while visible.

## Action buttons

| Button | What it does |
| --- | --- |
| **Launch game** | Starts the selected game through its launcher or opens a configured EXE. |
| **Stop game** | Ends processes in a running Steam game's installation folder. Save your progress first. |

## Extension settings

* Steam reads steamapps and libraryfolders.vdf. Enter the Steam installation folder or steam.exe if needed.
* Epic scans %LOCALAPPDATA%\com.epicgames.eglv2\installations.jsonl and the classic ProgramData manifests. You can also enter the full installations.jsonl path or its containing folder. GameShelf uses the catalog title when available and falls back to the folder name. Add a Manifests directory or a library with .egstore folders, one per line. An optional EpicGamesLauncher.exe override passes the game link directly to that client. Leave it empty to use Windows protocol handling. Some games require signing in first.
* Xbox scans XboxGames on fixed drives. Add library or game directories on other drives, one per line. Windows launches registered games by their Start menu IDs, so the Xbox app itself can live on any drive. A readable MicrosoftGame.config and matching Start entry are required. Protected WindowsApps-only installs and cloud games may be absent.
* Custom EXE files accepts one full local path per line. No arguments. Only add trusted files. The optional columns below give a name, a JPG or PNG up to 8 MiB and a Steam App ID.

    D:\Games\Example\Game.exe
    E:\Portal\portal.exe | Portal | E:\Covers\Portal.jpg | 400

For Epic, Xbox or local entries, use Extra game artwork with the displayed name. For example, use either or both lines below.

    Portal | 400
    Portal | E:\Covers\Portal.jpg

An ID supplies Steam store information for the corresponding edition. It does not change which copy launches. Local artwork takes priority. Xbox posters and galleries come from Microsoft with local logos as fallback. Epic uses cached catalog art, descriptions and available promotional images. Satisfactory also uses Steam App ID 526870. Without art or details the title and Play button still work. Playtime, running status and Stop are Steam-only.

## Privacy and access

No API key required. Online artwork uses public catalog IDs and image requests to Steam, Epic and Microsoft. No automatic online searches for EXE names. GameShelf records no play history or playtime. Disable the setting for local metadata only. Game names are shared with connected DashHub screens. Only give trusted people control and configuration access. They can launch games and editors can change executable paths. The extension uses Windows PowerShell Get-StartApps to match Xbox titles locally.

## Credits

Adapted from [DashHub’s Steam widget](https://github.com/alexistb2904/DashHub/tree/aad6d3ad7279734f8a06c407942563eeb26fc614/plugins/steam) by Alexis Thierry-Bellefond under the [MIT license](LICENSE).
