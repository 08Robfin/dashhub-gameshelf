"""GameShelf, adapted from DashHub Steam. See LICENSE."""
import asyncio
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import psutil
from aiohttp import web

from dashhub import keyart, xdg
from dashhub.api import Plugin, action, button, field, preset

API = "https://api.steampowered.com"
CDN = "https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/library_600x900.jpg"
STORE = "https://store.steampowered.com/api/appdetails"
STORE_LANGUAGE = {
    "fr": "french", "de": "german", "es": "spanish", "it": "italian", "pt": "brazilian", "nl": "dutch", "pl": "polish", "ru": "russian",
    "uk": "ukrainian", "tr": "turkish", "ja": "japanese", "zh": "schinese", "ko": "koreana", "id": "indonesian", "nb": "norwegian",
}
AVATAR_HOSTS = (".steamstatic.com", ".akamaihd.net", ".steamcommunity.com")
BAD = (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, TypeError, AttributeError, LookupError)
MAX_MANIFEST, MAX_LOCALCONFIG, MAX_COVER, MAX_STORE = 1 << 20, 32 << 20, 4 << 20, 1 << 20
COVER_NAMES = ("library_600x900.jpg", "library_600x900_2x.jpg", "library_capsule.jpg")
WIDE_NAMES = ("header.jpg",)
# Steam tools, runtimes and redistributables: installed like games, but nothing to play
TOOLS = {"228980", "1007", "1070560", "1391110", "1628350", "1493710", "2180100", "2348590", "250820", "1826330"}
TOOL_PREFIXES = ("proton ", "steam linux runtime", "steamworks ")
FRIENDS_EVERY, LIST_EVERY = 60, 900
PERSONA = {0: "offline", 1: "online", 2: "busy", 3: "away", 4: "snooze", 5: "online", 6: "online"}
STEAMID = re.compile(r"7656119\d{10}")
PRIVATE_METHODS = ("ISteamUser/GetFriendList", "IPlayerService/GetRecentlyPlayedGames")


def parse_vdf(text):
    """Reads KeyValues text into nested dicts with lowercase keys. Returns (tree, complete): complete is False for a file
    cut short (Steam still writing it) or broken; what could be read is kept. Comments, escapes and [$WIN32]-style
    conditions are handled. A key seen twice keeps its last value, and two blocks of the same name are merged."""
    root, stack, key, complete, i, n = {}, [], None, True, 0, len(text)
    node = root
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif c == "{":
            i += 1
            if key is None:
                complete = False
                child = {}
            else:
                child = node.get(key) if isinstance(node.get(key), dict) else {}
                node[key] = child
                key = None
            stack.append(node)
            node = child
        elif c == "}":
            i += 1
            if stack:
                node = stack.pop()
            else:
                complete = False
            if key is not None:
                complete = False
                key = None
        else:
            if c == '"':
                out, i = [], i + 1
                while i < n and text[i] != '"':
                    if text[i] == "\\" and i + 1 < n:
                        out.append({"n": "\n", "t": "\t"}.get(text[i + 1], text[i + 1]))
                        i += 2
                    else:
                        out.append(text[i])
                        i += 1
                if i >= n:
                    complete = False
                    break
                i += 1
                token = "".join(out)
            else:
                start = i
                while i < n and not text[i].isspace() and text[i] not in '{}"':
                    i += 1
                token = text[start:i]
                if token.startswith("[") and token.endswith("]"):
                    continue
            if key is None:
                key = token.lower()
            else:
                node[key] = token
                key = None
    if stack or key is not None:
        complete = False
    return root, complete


def dig(tree, *keys):
    for k in keys:
        tree = tree.get(k.lower()) if isinstance(tree, dict) else None
    return tree


def integer(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def is_appid(value):
    return isinstance(value, str) and value.isdigit() and 0 < len(value) <= 10


def candidates(home=None, platform=None):
    home = Path(home or Path.home())
    platform = platform or sys.platform
    out = []
    if platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                out.append(Path(str(winreg.QueryValueEx(key, "SteamPath")[0]).replace("/", "\\")))
        except (ImportError, OSError):
            pass
        for env in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(env):
                out.append(Path(os.environ[env]) / "Steam")
    elif platform == "darwin":
        out.append(home / "Library" / "Application Support" / "Steam")
    else:
        out += [home / ".steam" / "steam", home / ".local" / "share" / "Steam", home / ".steam" / "root",
                home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                home / "snap" / "steam" / "common" / ".local" / "share" / "Steam"]
    return out


def find_root(folder="", home=None, platform=None):
    for path in ([Path(os.path.expanduser(folder))] if str(folder or "").strip() else candidates(home, platform)):
        try:
            if (path / "steamapps").is_dir():
                return path.resolve()
        except OSError:
            continue
    return None


def library_folders(root, text):
    folders = [str(root)]
    tree, _ = parse_vdf(text)
    for key, value in (dig(tree, "libraryfolders") or {}).items():
        if not key.isdigit():
            continue
        path = value if isinstance(value, str) else value.get("path") if isinstance(value, dict) else None
        if path and path.strip():
            folders.append(path.strip().rstrip("/\\"))
    seen, out = set(), []
    for f in folders:
        k = os.path.normcase(os.path.normpath(f))
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def state_of(flags, to_download=0, downloaded=0):
    progress = round(min(max(downloaded / to_download, 0), 1), 3) if to_download > 0 else None
    if flags & ((1 << 9) | (1 << 23)):
        return "paused", progress
    if flags & sum(1 << b for b in (8, 10, 16, 17, 18, 19, 20, 21, 22)):
        return "updating", progress
    if flags & 2 or not flags & 4:
        return "update", progress
    return "ready", None


def read_manifest(text):
    tree, complete = parse_vdf(text)
    app = dig(tree, "AppState")
    if not complete or not isinstance(app, dict):
        return None
    appid = str(app.get("appid") or "")
    if not is_appid(appid) or appid in TOOLS:
        return None
    name = str(app.get("name") or "").strip() or f"App {appid}"
    if name.lower().startswith(TOOL_PREFIXES):
        return None
    state, progress = state_of(integer(app.get("stateflags")), integer(app.get("bytestodownload")), integer(app.get("bytesdownloaded")))
    folder = str(app.get("installdir") or "")
    return {"id": appid, "name": name, "last": integer(app.get("lastplayed")),
            "size": round(integer(app.get("sizeondisk")) / 1e9, 1), "state": state, "progress": progress,
            "dir": folder if folder not in ("", ".", "..") and not re.search(r"[/\\:]", folder) else None}


def last_played(text):
    """Per game, when it was last played and its minutes of play, from an account's localconfig.vdf."""
    tree, _ = parse_vdf(text)
    apps = dig(tree, "UserLocalConfigStore", "Software", "Valve", "Steam", "apps") or {}
    return {k: (integer(v.get("lastplayed")), integer(v.get("playtime"))) for k, v in apps.items()
            if is_appid(k) and isinstance(v, dict) and (integer(v.get("lastplayed")) > 0 or integer(v.get("playtime")) > 0)}


def library_cache(text):
    """Steam's own cache of a game's library page: achievements, and a description that works offline."""
    try:
        found = {k: v.get("data") for k, v in json.loads(text) if isinstance(v, dict)}
    except (ValueError, TypeError):
        return None
    out = {}
    desc, links, data = (found.get(k) if isinstance(found.get(k), dict) else {} for k in ("descriptions", "associations", "achievements"))
    if desc.get("strSnippet"):
        out["text"] = str(desc["strSnippet"])[:600]
    devs = [str(d.get("strName")) for d in links.get("rgDevelopers") or [] if isinstance(d, dict) and d.get("strName")]
    if devs:
        out["developer"] = ", ".join(devs)[:120]
    if integer(data.get("nTotal")) > 0:
        def one(a, done):
            image = str(a.get("strImage") or "")
            return {"name": str(a.get("strName") or "")[:80], "text": str(a.get("strDescription") or "")[:160],
                    "image": image if avatar_ok(image) else None, "done": done}
        got = sorted((a for a in data.get("vecHighlight") or [] if isinstance(a, dict)), key=lambda a: -integer(a.get("rtUnlocked")))
        # a hidden achievement not unlocked yet keeps its secret
        todo = [a for a in data.get("vecUnachieved") or [] if isinstance(a, dict) and not a.get("bHidden")]
        out["achievements"] = {"done": integer(data.get("nAchieved")), "total": integer(data.get("nTotal")),
                               "list": ([one(a, True) for a in got] + [one(a, False) for a in todo])[:12]}
    return out


def same_path(arg, base):
    if os.sep == "/":
        # Proton runs a game as Z:\home\...\Game.exe
        arg = re.sub(r"^[A-Za-z]:", "", arg.replace("\\", "/"))
    return os.path.normcase(arg).startswith(base)


def stop_game(folder):
    """Ends what runs from the game's folder: its executable, or under Proton the wine process that runs it."""
    base = os.path.normcase(str(folder)).rstrip("/\\") + os.sep
    found = 0
    for proc in psutil.process_iter(["exe", "cmdline"]):
        if proc.pid != os.getpid() and any(same_path(a, base) for a in [proc.info["exe"] or "", *(proc.info["cmdline"] or [])]):
            try:
                proc.terminate()
                found += 1
            except psutil.Error:
                pass
    return found


def running_from_registry_vdf(text):
    tree, _ = parse_vdf(text)
    return str(integer(dig(tree, "Registry", "HKCU", "Software", "Valve", "Steam", "RunningAppID")))


def inside(base, path):
    try:
        real, top = os.path.realpath(path), os.path.realpath(base)
    except OSError:
        return False
    return os.path.commonpath([real, top]) == top and os.path.isfile(real)


def find_cover(root, appid, names=COVER_NAMES):
    """A cover in Steam's library cache that belongs to this app id: <appid>/<name> (also one or two folders deeper, as
    newer Steam keeps them under a hash) or <appid>_<name> (older Steam). Only files that resolve inside the cache."""
    if not is_appid(appid):
        return None
    cache = Path(root) / "appcache" / "librarycache"
    folder = cache / appid
    for name in names:
        options = [folder / name]
        if folder.is_dir():
            try:
                options += sorted(p for p in folder.glob(f"*/{name}")) + sorted(p for p in folder.glob(f"*/*/{name}"))
            except OSError:
                pass
        options.append(cache / f"{appid}_{name}")
        for path in options:
            try:
                if inside(cache, path) and 0 < path.stat().st_size <= MAX_COVER:
                    return path
            except OSError:
                continue
    return None


class Library:
    def __init__(self):
        self.files = {}
        self.dirs = {}

    def _read(self, path, limit, parse):
        try:
            st = path.stat()
        except OSError:
            self.files.pop(str(path), None)
            return None
        key = str(path)
        known = self.files.get(key)
        if known and known[0] == (st.st_mtime_ns, st.st_size):
            return known[1]
        value = None
        if st.st_size <= limit:
            try:
                value = parse(path.read_text("utf-8", errors="replace"))
            except OSError:
                value = None
        self.files[key] = ((st.st_mtime_ns, st.st_size), value)
        return value

    def scan(self, root):
        root = Path(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if not vdf.is_file():
            vdf = root / "config" / "libraryfolders.vdf"
        folders = self._read(vdf, MAX_MANIFEST, lambda text: library_folders(root, text)) or [str(root)]
        played = {}
        users = root / "userdata"
        try:
            configs = sorted((d / "config" / "localconfig.vdf" for d in users.iterdir() if d.is_dir()), key=_mtime)
        except OSError:
            configs = []
        for config in configs:
            # every account that signed in here: the newest play wins
            for appid, (at, minutes) in (self._read(config, MAX_LOCALCONFIG, last_played) or {}).items():
                was = played.get(appid, (0, 0))
                played[appid] = (max(was[0], at), max(was[1], minutes))
        games, seen = {}, set()
        for folder in folders:
            apps = Path(folder) / "steamapps"
            try:
                files = sorted(apps.glob("appmanifest_*.acf"))
            except OSError:
                continue
            for file in files:
                seen.add(str(file))
                game = self._read(file, MAX_MANIFEST, read_manifest)
                if not game:
                    continue
                at, minutes = played.get(game["id"], (0, 0))
                installdir = game["dir"]
                game = {**{k: v for k, v in game.items() if k != "dir"}, "last": max(game["last"], at), "minutes": minutes}
                other = games.get(game["id"])
                # a game in two libraries (a copy left behind): keep the one ready to play
                if not other or (other["state"] != "ready" and game["state"] == "ready"):
                    games[game["id"]] = game
                    self.dirs[game["id"]] = Path(folder).resolve() / "steamapps" / "common" / installdir if installdir else None
        for key in [k for k in self.files if k.endswith(".acf") and k not in seen]:
            del self.files[key]
        return sorted(games.values(), key=lambda g: (-g["last"], g["name"].casefold()))

    def cache(self, root, appid):
        try:
            files = [d / "config" / "librarycache" / f"{appid}.json" for d in (Path(root) / "userdata").iterdir() if d.is_dir()]
        except OSError:
            return None
        files = [f for f in files if f.is_file()]
        # the account that used this PC last
        return self._read(max(files, key=_mtime), MAX_LOCALCONFIG, library_cache) if files else None

    def running(self, root):
        if sys.platform == "win32":
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                    found = str(int(winreg.QueryValueEx(key, "RunningAppID")[0]))
            except (ImportError, OSError, ValueError):
                found = "0"
        else:
            found = "0"
            for path in (Path.home() / ".steam" / "registry.vdf", Path(root) / "registry.vdf"):
                if path.is_file():
                    found = self._read(path, MAX_MANIFEST, running_from_registry_vdf) or "0"
                    break
        return found if found != "0" else ""


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def avatar_ok(url):
    """Only Steam's own image hosts, over https: the URL comes from Steam's answer, not from the screen."""
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").endswith(AVATAR_HOSTS)


def store_page(found, appid):
    """What the game sheet shows of the store's answer: plain text and the addresses of Steam's own images."""
    data = (found.get(appid) or {}).get("data") if isinstance(found.get(appid), dict) else None
    if not isinstance(data, dict):
        return None
    text = lambda v: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", str(v or "")))).strip()
    urls = [s["path_thumbnail"] for s in data.get("screenshots") or [] if isinstance(s, dict) and avatar_ok(str(s.get("path_thumbnail")))][:10]
    score = (data.get("metacritic") or {}).get("score") if isinstance(data.get("metacritic"), dict) else None
    return {
        "text": text(data.get("short_description"))[:600],
        "genres": [text(g.get("description")) for g in data.get("genres") or [] if isinstance(g, dict)][:5],
        "released": text((data.get("release_date") or {}).get("date")) if isinstance(data.get("release_date"), dict) else "",
        "developer": text(", ".join(str(d) for d in data.get("developers") or [])[:120]),
        "score": integer(score) or None, "shots": urls,
    }


def open_url(url):
    if sys.platform == "win32":
        os.startfile(url)
    else:
        xdg.spawn(["open" if sys.platform == "darwin" else "xdg-open", url])


import ctypes
import subprocess
import hashlib
import string
import xml.etree.ElementTree as ET
from urllib.parse import quote
from functools import lru_cache


def lines(value):
    return [v.strip() for v in (value or "").splitlines() if v.strip()]


def local(value):
    p = Path(os.path.expandvars(str(value).strip().strip('"')))
    if not p.is_absolute() or len(p.drive) != 2:
        raise ValueError("Use a local drive path")
    return p


def read_json(path):
    if path.stat().st_size > 4 << 20:
        raise ValueError()
    return json.loads(path.read_text("utf-8-sig"))


@lru_cache(maxsize=1)
def start_apps(period):
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"
    try:
        rows = json.loads(subprocess.check_output([str(exe), "-NoProfile", "-NonInteractive", "-Command", command],
                          creationflags=subprocess.CREATE_NO_WINDOW, timeout=12, stderr=subprocess.DEVNULL).decode("utf-8-sig"))
        return {r["AppID"]: r["Name"] for r in rows if re.fullmatch(r"[\w.-]+![\w.-]+", r["AppID"])}
    except (*BAD, subprocess.SubprocessError):
        return {}


def safe_glob(root, pattern):
    try:
        return list(root.glob(pattern))
    except OSError:
        return []


def epic_logs():
    for base in (Path.home() / "AppData/Local", Path(os.environ.get("LOCALAPPDATA") or Path.home())):
        yield base / "com.epicgames.eglv2/installations.jsonl"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Epic Games\EpicGamesLauncher") as key:
            yield local(winreg.QueryValueEx(key, "AppDataPath")[0]) / "installations.jsonl"
    except (ImportError, OSError, ValueError):
        pass


def epic_installs(path):
    latest = {}
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and isinstance(row.get("installationId"), str):
                        latest[row["installationId"]] = row
                except ValueError:
                    continue
    except OSError:
        return
    for row in latest.values():
        try:
            if row.get("complete") is not True or not row.get("launchExecutable"):
                continue
            root = local(row["dir"])
            parts = [row[k] for k in ("namespace", "itemId", "artifactId")]
            if root.is_dir() and all(re.fullmatch(r"[\w.-]+", part) for part in parts):
                yield row.get("displayName") or root.name, ":".join(parts), root
        except BAD:
            continue


from datetime import datetime

def optional(path):
    try:
        if path.stat().st_size <= 64 << 20:
            data = json.loads(path.read_text("utf-8-sig"))
            return data if isinstance(data, dict) else {}
    except BAD:
        pass
    return {}


def epic_info(log, installed, meta, games, art):
    base = log.parent
    items = optional(base/"cache/prod/catalog-cache.json").get("items", {})
    last = optional(base/"last-played.json")
    sizes = optional(base/"cache/disk-size-cache.json").get("entries", [])
    for gid, target in installed:
        try:
            item_id = target.split(":")[1]
            item = items.get(item_id, {}).get("item", {})
            game = games[gid]
            if item.get("title"):
                game["name"] = str(item["title"])[:140]
            for user in last.values():
                if isinstance(user, dict) and user.get(target):
                    game["last"] = max(game["last"], int(datetime.fromisoformat(user[target].replace("Z","+00:00")).timestamp()))
            for entry in sizes:
                if entry.get("app_id",{}).get("itemId") == item_id:
                    game["size"] = round(entry["bytes"]/1e9,1)
            images = sorted(item.get("keyImages") or [], key=lambda i: {"DieselGameBoxTall":0,"DieselGameBox":1,"Featured":2}.get(i.get("type"),3))
            urls=[]
            for image in images:
                if image.get("type") in ("AndroidIcon","Icon"):
                    continue
                code = image.get("md5") or ""
                if re.fullmatch("[a-fA-F0-9]{32}", code):
                    path = base/"images"/(code+".jpg")
                    if path.is_file() and inside(base/"images",path):
                        art.setdefault(gid,path)
                url=image.get("url","")
                if re.match(r"https://cdn\d*\.epicgames\.com/",url):
                    urls.append(url)
            meta[gid].update(poster=urls[0] if urls else "",shots=urls[1:11],
                developer=str(item.get("developer") or "")[:120],
                text=re.sub("<[^>]+>", "", str(item.get("description") or ""))[:600])
        except BAD:
            continue


def microsoft(data):
    product=data["Product"]["LocalizedProperties"][0]
    images={}
    for image in product.get("Images",[]):
        url=image.get("Uri","")
        if url.startswith("//"):
            url="https:"+url
        if url.startswith("https://store-images.s-microsoft.com/"):
            images.setdefault(image.get("ImagePurpose"),[]).append(url)
    posters=images.get("Poster") or images.get("BoxArt") or images.get("Logo") or []
    shots=images.get("Screenshot",[])+images.get("TitledHeroArt",[])+images.get("SuperHeroArt",[])
    return dict(poster=posters[0]+"?w=480" if posters else "",shots=[x+"?w=960" for x in shots[:10]],
                text=str(product.get("ShortDescription") or product.get("ProductDescription") or "")[:600],
                developer=product.get("DeveloperName") or product.get("PublisherName") or "")



def extras(config, meta=None):
    if meta is None: meta = {}
    games, targets, art, links, issues = {}, {}, {}, {}, []
    def add(source, name, target, image=None, size=0, app=""):
        gid = source.lower() + "-" + hashlib.sha256(str(target).casefold().encode()).hexdigest()[:24]
        games[gid] = dict(id=gid, name=name, source=source, state="ready", last=0, minutes=0, size=size)
        targets[gid] = (source, target)
        meta[gid] = {}
        if image:
            art[gid] = image
        if is_appid(app):
            links[gid] = app
        return gid

    for n, line in enumerate(lines(config.get("custom")), 1):
        try:
            path, title, image, app = ([x.strip() for x in line.split("|")] + [""]*3)[:4]
            exe = local(path)
            if exe.suffix.lower() != ".exe" or not exe.is_file():
                raise ValueError()
            gid = add("Local", title or exe.stem, exe, app=app)
            if image:
                art[next(k for k,v in targets.items() if v == ("Local", exe))] = local(image)
        except BAD:
            issues.append(f"Check EXE line {n}")

    base = Path(os.environ.get("ProgramData", "C:/ProgramData"))
    dirs = [base / "Epic/EpicGamesLauncher/Data/Manifests"]
    logs = set(epic_logs())
    for line in lines(config.get("epic")):
        try:
            p = local(line)
            if p.name.lower() == "installations.jsonl" and p.is_file():
                logs.add(p)
                continue
            if p.suffix.lower() == ".exe":
                p = p.parent
            if not p.is_dir():
                raise ValueError()
            logs.add(p / "installations.jsonl")
            dirs.extend([p, p/"Data/Manifests", p/"EpicGamesLauncher/Data/Manifests", p/"Epic/EpicGamesLauncher/Data/Manifests",
                         p/".egstore", *safe_glob(p, "*/.egstore")])
        except BAD:
            issues.append("Check Epic folder")
    seen_epic = set()
    for log in sorted(logs):
        installed = []
        for title, target, root in epic_installs(log):
            seen_epic.add(target.split(":")[-1])
            gid = add("Epic", title, target)
            if target == "crab:b915dfe8dcf74770841c82a4162dc954:CrabEA":
                links[gid] = "526870"  # Same title on Steam, for its gallery only
            installed.append((gid,target))
        if installed:
            epic_info(log,installed,meta,games,art)
    for folder in dict.fromkeys(dirs):
        for file in [*safe_glob(folder, "*.item"), *safe_glob(folder, "*.mancpn")]:
            try:
                data = read_json(file)
                if data.get("bIsIncompleteInstall") or data.get("bIsApplication") is False:
                    continue
                app = data["AppName"]
                if data.get("MainGameAppName") not in (None, "", app):
                    continue
                root = local(data["InstallLocation"]) if file.suffix == ".item" else file.parent.parent
                if not root.is_dir() or not re.fullmatch(r"[\w.-]+", app):
                    continue
                if file.suffix == ".item" and not data.get("LaunchExecutable"):
                    continue
                if app not in seen_epic and ("Epic", app) not in targets.values():
                    gid = add("Epic", data.get("DisplayName") or root.name, app, size=round(integer(data.get("InstallSize"))/1e9, 1))
            except BAD:
                continue

    roots = [Path(f"{d}:/XboxGames") for d in string.ascii_uppercase if os.name == "nt" and
             ctypes.windll.kernel32.GetDriveTypeW(f"{d}:\\") == 3]
    for line in lines(config.get("xbox")):
        try:
            p = local(line)
            if not p.is_dir():
                raise ValueError()
            roots.extend([p, p/"XboxGames"])
        except BAD:
            issues.append("Check Xbox folder")
    files = set()
    for root in roots:
        for pattern in ("MicrosoftGame.config", "Content/MicrosoftGame.config", "*/MicrosoftGame.config", "*/Content/MicrosoftGame.config"):
            files.update(safe_glob(root, pattern))
    apps = start_apps(int(time.monotonic()/180)) if files else {}
    for file in sorted(files):
        try:
            if file.stat().st_size > 2 << 20:
                continue
            xml = ET.parse(file)
            ident = xml.find("{*}Identity").get("Name").lower() + "_"
            entries = [k for k in apps if k.lower().startswith(ident)]
            ids = [e.get("Id","").lower() for e in xml.findall(".//{*}Executable")]
            key = next((k for k in entries if k.split("!")[1].lower() in ids), entries[0] if entries else None)
            if not key:
                issues.append("Xbox registration missing for " + file.parent.parent.name)
                continue
            logo = None
            visuals = xml.find("{*}ShellVisuals")
            if visuals is not None:
                candidate = file.parent / visuals.get("Square150x150Logo", "")
                if inside(file.parent, candidate):
                    logo = candidate
            gid = add("Xbox", apps[key], key, logo)
            storeid = (xml.findtext("{*}StoreId") or "").strip()
            if re.fullmatch("[A-Za-z0-9]{12}",storeid):
                meta[gid]["product"] = storeid
        except (*BAD, ET.ParseError):
            continue
    for line in lines(config.get("artwork")):
        try:
            name, value = map(str.strip, line.split("|", 1))
            for gid, game in games.items():
                if game["name"].casefold() == name.casefold():
                    if is_appid(value):
                        links[gid] = value
                    else:
                        art[gid] = local(value)
                        meta[gid]["manual"] = True
        except BAD:
            issues.append("Check artwork mapping")
    return list(games.values()), targets, art, links, issues


def launcher(path, expected, args):
    exe = local(path)
    if exe.is_dir():
        exe = exe / expected
    if exe.name.lower() != expected.lower() or not exe.is_file():
        raise OSError()
    subprocess.Popen([str(exe), *args], cwd=str(exe.parent))


def launch_extra(source, target, epic_path):
    if source == "Epic":
        uri = "com.epicgames.launcher://apps/" + quote(target, safe="") + "?action=launch&silent=true"
        if epic_path:
            launcher(epic_path, "EpicGamesLauncher.exe", [uri])
        else:
            open_url(uri)
    elif source == "Xbox":
        subprocess.Popen([str(Path(os.environ["SystemRoot"])/"explorer.exe"), "shell:AppsFolder\\" + target])
    elif source == "Local" and target.is_file() and target.suffix.lower() == ".exe":
        subprocess.Popen([str(target)], cwd=str(target.parent))
    else:
        raise OSError()


def picture(file):
    if file and file.is_file() and file.stat().st_size <= 8 << 20:
        data = file.read_bytes()
        for prefix, mime in [(b"\x89PNG\r\n\x1a\n","image/png"), (b"\xff\xd8\xff","image/jpeg")]:
            if data.startswith(prefix):
                return data, mime


class GameShelf(Plugin):
    id = "gameshelf"
    name = "gameshelf.name"
    description = "gameshelf.description"
    icon = "gamepad"
    interval = 60
    on_demand = True
    settings = [
        field("folder", "gameshelf.steam_folder", help="gameshelf.steam_folder_help"),
        field("epic_exe", "gameshelf.epic_exe", help="gameshelf.epic_exe_help"),
        field("epic", "gameshelf.epic", kind="textarea", help="gameshelf.epic_help"),
        field("xbox", "gameshelf.xbox", kind="textarea", help="gameshelf.xbox_help"),
        field("custom", "gameshelf.custom", kind="textarea", help="gameshelf.custom_help"),
        field("artwork", "gameshelf.artwork", kind="textarea", help="gameshelf.artwork_help"),
        field("cdn", "gameshelf.covers_from_steam", kind="bool", default=True, help="gameshelf.covers_from_steam_help"),
    ]


    widgets = [
        dict(type="gameshelf.library", may=["gameshelf.launch", "gameshelf.stop"], needs=[], label="gameshelf.library", icon="gamepad", w=8, h=4, fields=[
            field("sort", "gameshelf.sort", kind="select", default="recent", choices=[
                ["recent","gameshelf.recent"],["alpha","gameshelf.alpha"],["manual","gameshelf.manual"],
                ["size","gameshelf.big"]], help="gameshelf.sort_help"),
            field("source", "gameshelf.platform", kind="select", default="All",
                  choices=[[x,x] for x in ("All","Steam","Epic","Xbox","Local")]),
            field("tap", "gameshelf.on_tap", kind="select", default="sheet", choices=[
                ["sheet", "gameshelf.show_the_game"], ["launch", "gameshelf.start_the_game"], ["none", "gameshelf.nothing"]], help="gameshelf.on_tap_help"),
            field("count", "gameshelf.games_shown", kind="range", default=100, min=1, max=500, step=1),
            field("coverScale", "gameshelf.cover_scale", kind="range", default=100, min=75, max=250, step=5, help="gameshelf.scale_help"),
            field("layout", "gameshelf.layout", kind="variant", default="grid", choices=[
                ["grid", "gameshelf.layout_grid"], ["shelf", "gameshelf.layout_shelf"]]),
            field("names", "gameshelf.show_names", kind="bool", default=True),
            field("games", "gameshelf.game", kind="remote", url="/p/gameshelf/games", multi=True, default=[]),
        ]),
    ]
    stream_deck_support = {"gameshelf.library": "keys"}

    async def start(self):
        self.library = Library()
        self.images, self.store = {}, {}
        self.games, self.issues = [], []
        self.targets, self.art, self.links = {}, {}, {}
        self.root = None
        self.lock = asyncio.Lock()
        self.meta, self.catalog, self.galleries = {}, {}, {}
    async def configure(self):
        self.catalog.clear()
        self.galleries.clear()
        self.images.clear()
        self.store.clear()
        await self.poll()

    def status(self):
        return " · ".join(self.issues[:3]) or None

    async def poll(self):
        async with self.lock:
            folder = (self.config.get("folder") or "").strip().strip('"')
            if folder.lower().endswith("steam.exe"):
                folder = str(Path(folder).parent)
            try:
                root = await asyncio.to_thread(find_root, folder)
            except (OSError, ValueError):
                root = None
            steam_games, running = await asyncio.to_thread(self._scan, root) if root else ([], "")
            meta = {}
            others, targets, art, links, issues = await asyncio.to_thread(extras, dict(self.config),meta)
            self.meta = meta
            if folder and not root:
                issues.append("Check Steam folder")
            self.root, self.targets, self.art, self.links, self.issues = root, targets, art, links, issues
            self.games = sorted([dict(g, source="Steam") for g in steam_games] + others,
                                key=lambda g: g["name"].casefold())
            self.publish({"found": True, "running_id": running, "games": len(self.games)})
            self.publish(self.games, part="library")

    def _scan(self, root):
        return self.library.scan(root), self.library.running(root)

    def routes(self):
        return [("GET", "games", self._games_route), ("GET", "cover", self._cover), ("GET", "details", self._details), ("GET","shot",self._shot)]

    def _appid(self, gid):
        if not any(g["id"] == gid for g in self.games):
            raise web.HTTPNotFound()
        return self.links.get(gid, gid if is_appid(gid) else "")

    async def _games_route(self, req):
        return web.json_response([{"value": g["id"], "label": g["name"] + " · " + g["source"], "icon": "gamepad"} for g in sorted(self.games, key=lambda g: g["name"].casefold())])

    async def _native(self,gid):
        info=self.meta.get(gid,{})
        page={k:info[k] for k in ("poster","shots","text","developer") if info.get(k)}
        if not self.config.get("cdn",True):
            return {k:v for k,v in page.items() if k not in ("shots","poster")}
        product=info.get("product")
        if product:
            if product not in self.catalog:
                try:
                    async with self.http.get("https://displaycatalog.mp.microsoft.com/v7.0/products/"+product,
                            params={"market":"US","languages":"en-us"},allow_redirects=False,timeout=9) as r:
                        if r.status==200:
                            self.catalog[product]=microsoft(json.loads(await bounded(r,8<<20)))
                except BAD:
                    pass
            page.update(self.catalog.get(product,{}))
        return page

    async def _remote(self,url):
        if not self.config.get("cdn",True) or not url:
            return None
        pic=await self._image(url,("media",url))
        if pic:
            return web.Response(body=pic[0],content_type=pic[1],headers={"Cache-Control":"private, max-age=3600"})

    async def _shot(self,req):
        gid=req.query.get("id","")
        self._appid(gid)
        index=integer(req.query.get("i"))
        gallery=self.galleries.get(gid,[])
        if 0 <= index < len(gallery):
            response=await self._remote(gallery[index])
            if response is not None:
                return response
        raise web.HTTPNotFound()

    async def _cover(self, req):
        appid = str(req.query.get("id") or "")
        self._appid(appid)
        info=self.meta.get(appid,{})
        if info.get("product") and not info.get("manual"):
            response=await self._remote((await self._native(appid)).get("poster"))
            if response is not None:
                return response
        if appid in self.art:
            try:
                pic = await asyncio.to_thread(picture, self.art[appid])
                if pic:
                    return web.Response(body=pic[0], content_type=pic[1], headers={"Cache-Control":"private, max-age=60"})
            except OSError:
                pass
        if info.get("poster"):
            response=await self._remote(info["poster"])
            if response is not None:
                return response
        appid = self._appid(appid)
        if not appid:
            raise web.HTTPNotFound()
        headers = {"Cache-Control": "private, max-age=86400"}
        if self.root is not None:
            path = await asyncio.to_thread(find_cover, self.root, appid)
            if path:
                return web.Response(body=await asyncio.to_thread(path.read_bytes), content_type="image/jpeg", headers=headers)
        if self.config.get("cdn",True):
            body = await self._image(CDN.format(appid=appid), ("cdn", appid))
            if body:
                return web.Response(body=body[0], content_type=body[1], headers=headers)
        if self.root is not None:
            path = await asyncio.to_thread(find_cover, self.root, appid, WIDE_NAMES)
            if path:
                return web.Response(body=await asyncio.to_thread(path.read_bytes), content_type="image/jpeg", headers=headers)
        raise web.HTTPNotFound()

    async def _page(self, req):
        """The store page of an installed game, only when the user allowed asking Steam: it sees which game is asked for."""
        appid = str(req.query.get("id") or "")
        appid = self._appid(appid)
        if not appid:
            return None
        if not self.config.get("cdn",True):
            return None
        key = (appid, STORE_LANGUAGE.get(str(req.query.get("lang") or ""), "english"))
        if key not in self.store:
            try:
                async with self.http.get(STORE, params={"appids": appid, "l": key[1]}, allow_redirects=False) as r:
                    data = await bounded(r, MAX_STORE) if r.status == 200 else b""
                page = store_page(json.loads(data), appid) if 0 < len(data) <= MAX_STORE else None
            except BAD:
                page = None
            if page is None:
                return None
            if len(self.store) >= 100:
                self.store.pop(next(iter(self.store)))
            self.store[key] = page
        return self.store[key]

    async def _details(self, req):
        store = await self._page(req)
        local = await asyncio.to_thread(self.library.cache, self.root, req.query["id"]) if self.root and is_appid(req.query["id"]) else None
        page = {**(local or {}), **{k: v for k, v in (store or {}).items() if v}}
        if not self.config.get("cdn",True) and "achievements" in page:
            page["achievements"] = {**page["achievements"], "list": [{**a, "image": None} for a in page["achievements"]["list"]]}
        gid=req.query["id"]
        native=await self._native(gid)
        shots=list(dict.fromkeys((page.get("shots") or [])+(native.get("shots") or [])))[:12]
        page={**native,**page}
        game=next((g for g in self.games if g["id"]==gid),None)
        if game and str(page.get("text") or "").strip().casefold()==game["name"].casefold():
            page.pop("text",None)
        page.pop("poster",None)
        self.galleries[gid]=shots
        page["shots"]=[f"/p/gameshelf/shot?id={gid}&i={idx}" for idx in range(len(shots))]
        return web.json_response(page)

    async def _image(self, url, key):
        if key in self.images:
            return self.images[key]
        if key[0] == "avatar" and not avatar_ok(url):
            return None
        try:
            async with self.http.get(url, allow_redirects=False) as r:
                kind = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if r.status != 200 or kind not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                    found = None
                else:
                    data = await bounded(r, MAX_COVER)
                    found = (data, kind) if 0 < len(data) <= MAX_COVER else None
        except BAD:
            return None
        if not found:
            return None
        if len(self.images) >= 60:
            self.images.pop(next(iter(self.images)))
        self.images[key] = found
        return found

    @action("launch", "gameshelf.launch_game", icon="gamepad", short="gameshelf.launch_game", fields=[
        field("game", "gameshelf.game", kind="remote", url="/p/gameshelf/games", custom=True, help="gameshelf.game_help"),
    ])
    async def launch(self, game=""):
        match = await self._installed(game)
        try:
            if match["id"] in self.targets:
                await asyncio.to_thread(launch_extra, *self.targets[match["id"]], self.config.get("epic_exe"))
            elif self.config.get("folder") and self.root and (self.root / "steam.exe").is_file():
                await asyncio.to_thread(launcher, self.root, "steam.exe", ["-applaunch", match["id"]])
            else:
                await asyncio.to_thread(open_url, f"steam://rungameid/{int(match['id'])}")
        except (OSError, RuntimeError, ValueError):
            raise RuntimeError(self.t("gameshelf.steam_did_not_start")) from None
        self.refresh()

    @action("stop", "gameshelf.stop_game", icon="stop", short="gameshelf.stop_game", fields=[
        field("game", "gameshelf.game", kind="remote", url="/p/gameshelf/games", custom=True, help="gameshelf.stop_help"),
    ])
    async def end_game(self, game=""):
        match = await self._installed(game)
        folder = self.library.dirs.get(match["id"])
        if not folder or not await asyncio.to_thread(stop_game, folder):
            raise RuntimeError(self.t("gameshelf.game_not_running"))
        asyncio.get_running_loop().call_later(3, self.refresh)

    async def _installed(self, game):
        appid = str(game or "").strip()
        if not self.games:
            await self.poll()
        match = next((g for g in self.games if g["id"] == appid), None) or \
            next((g for g in self.games if appid and g["name"].casefold() == appid.casefold()), None)
        if not match:
            raise RuntimeError(self.t("gameshelf.game_not_installed"))
        return match

    def _deck_url(self, route, sid):
        return f"http://127.0.0.1:{self.host.settings['port']}/p/gameshelf/{route}?id={sid}"

    def stream_deck(self, w, wide, high):
        s, keys = self.host.state.get("gameshelf") or {}, wide * high
        picked = {str(g.get("value", g)) if isinstance(g, dict) else str(g) for g in w.get("games") or []}
        games = [g for g in self.host.state.get("gameshelf_library") or [] if w.get("source","All") in ("All",g["source"]) and (not picked or g["id"] in picked)]
        order = [str(g.get("value",g)) if isinstance(g,dict) else str(g) for g in w.get("games") or []]
        mode=w.get("sort","recent")
        if mode=="manual" and order:
            games.sort(key=lambda g:order.index(g["id"]))
        elif mode in ("recent","size"):
            games.sort(key=lambda g:-g[{"recent":"last","size":"size"}[mode]])
        games=games[:max(1,int(keyart.number(w.get("count")) or 100))]
        if not s.get("found") or not games:
            return keyart.away("steam" if not s.get("found") else "gamepad")
        faces = []
        for g in games[:keys]:
            running, src = g["id"] == s.get("running_id"), keyart.image(self._deck_url("cover", g["id"]))
            mark = "gamepad" if running else "download" if g["state"] != "ready" else None
            face = {"t": "cover", "src": src, "over": mark} if src else {**keyart.say(g["name"], 1)[0], "icon": mark or "gamepad"}
            faces.append({**face, "fill": "on" if running else None,
                          "do": None if running or w.get("tap") == "none" else [{"do": "gameshelf.launch", "game": g["id"]}]})
        return {"faces": faces}

async def bounded(response, limit):
    body = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        body.extend(chunk)
        if len(body) > limit:
            return b""
    return bytes(body)
