#!/usr/bin/env python3
"""Daily updater for the uaococ IPA SideStore source.

Each app is tracked directly from its own GitHub repository's latest
release (derived from the app's current downloadURL). Only the current
version entry (versions[0] and its top-level mirrors) is rewritten in
place; app order, descriptions, icons and news are preserved.

IPA picking, in order:
  1. exact same asset filename as the current download
  2. SideStore variant of the same naming pattern
  3. same naming pattern (version numbers / store tokens normalised)
  4. the only IPA in the release
  5. the most similar filename, if it clearly wins
Otherwise the app is skipped and left unchanged.

Version comes from the release tag (leading "v" stripped). For moving
tags ("latest", "nightly") the version is parsed from the asset
filename (an optional "v" before the version is tolerated, e.g.
"WQManager-v0.7.1-...-unsigned.ipa"); if the filename carries no
version (e.g. "SideStore.ipa") it is parsed from the release name
(e.g. "SideStore 0.7.0-20261218.6+da3afa4"); if that also fails the
current version string is kept and only the file (URL/size/date) is
refreshed.
"""
import difflib
import json
import os
import re
import sys
import urllib.request
import urllib.error
from urllib.parse import unquote

SOURCE_NAME = "uaococ"
SOURCE_IDENTIFIER = "com.uaococ.app.source"
SOURCE_DESCRIPTION = (
    "uaococ 自行维护的 SideStore 订阅源（AltStore 格式）：每个应用直接从其 "
    "GitHub 仓库的最新 release 拉取，有多个商店分包时取 SideStore 版，"
    "不再依赖其他订阅源。每天自动检查更新。"
)
SOURCE_ICON = "https://raw.githubusercontent.com/uaococ/source/main/icon.jpg"
SOURCE_WEBSITE = "https://github.com/uaococ/source"

GH_PROXY_RE = re.compile(r"https://gh-proxy\.(?:com|org)/")


def strip_gh_proxy(obj):
    """Remove gh-proxy prefixes everywhere (Tina's rule: direct links only)."""
    if isinstance(obj, str):
        return GH_PROXY_RE.sub("", obj)
    if isinstance(obj, list):
        return [strip_gh_proxy(v) for v in obj]
    if isinstance(obj, dict):
        return {k: strip_gh_proxy(v) for k, v in obj.items()}
    return obj


TOKEN = os.environ.get("GITHUB_TOKEN", "")
URL_RE = re.compile(
    r"^https://github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/(.+)$")
STORE_TOKENS = ("sidestore", "altstore", "github")


def api(path):
    req = urllib.request.Request("https://api.github.com" + path)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if TOKEN:
        req.add_header("Authorization", "Bearer " + TOKEN)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def pattern(name):
    """Normalise a filename for pattern comparison."""
    s = unquote(name).lower()
    for tok in STORE_TOKENS:
        s = s.replace(tok, "@store@")
    s = re.sub(r"\d+(?:[._+-]\d+)*", "@ver@", s)
    s = re.sub(r"[0-9a-f]{7,40}", "@hash@", s)
    return s


def pick_asset(assets, current_file):
    ipas = [a for a in assets if a["name"].lower().endswith(".ipa")]
    if not ipas:
        return None, "no IPA in latest release"
    cur = unquote(current_file)
    for a in ipas:
        if unquote(a["name"]) == cur:
            return a, "same filename"
    cur_pat = pattern(cur)
    same_pat = [a for a in ipas if pattern(a["name"]) == cur_pat]
    if same_pat:
        for a in same_pat:
            if "sidestore" in a["name"].lower():
                return a, "SideStore variant"
        if len(same_pat) == 1:
            return same_pat[0], "same pattern"
        # several same-pattern non-SideStore variants: fall through to similarity
    if len(ipas) == 1:
        return ipas[0], "only IPA"
    scored = sorted(
        ((difflib.SequenceMatcher(None, cur_pat, pattern(a["name"])).ratio(), a)
         for a in ipas),
        key=lambda t: t[0], reverse=True)
    if scored[0][0] >= 0.6 and scored[0][0] - scored[1][0] >= 0.08:
        return scored[0][1], "most similar"
    return None, "multiple IPAs, no clear match"


MOVING_VERSION_RE = (
    r"(\d+\.\d+(?:\.\d+)?(?:-\d{8}\.\d+(?:\+[0-9a-f]+)?)?)")


def version_from(tag, asset_name, current_version, release_name=""):
    if tag in ("latest", "nightly"):
        # moving tag: try <name>-<version>-... / <name>_<version>.ipa
        # patterns, tolerating a "v" before the version
        # (e.g. WQManager-v0.7.1-20261218.170-unsigned.ipa)
        stem = re.sub(r"\.ipa$", "", asset_name, flags=re.I)
        m = re.search(r"[-_]v?" + MOVING_VERSION_RE + r"(?:[-_]|$)", stem)
        if m:
            return current_version if current_version.startswith(
                m.group(1)) else m.group(1)
        # filename carries no version (e.g. SideStore.ipa): fall back
        # to the release name (e.g. "SideStore 0.7.0-20261218.6+da3afa4").
        # A dotted version is required, so names like
        # "Nightly Release @ 20261214" do not match.
        m = re.search(r"(?<![\d.])" + MOVING_VERSION_RE + r"(?![\d.])",
                      release_name or "")
        if m:
            return current_version if current_version.startswith(
                m.group(1)) else m.group(1)
        return current_version
    v = tag[1:] if tag.startswith("v") and len(tag) > 1 and tag[1].isdigit() else tag
    v = re.sub(r"-release$", "", v)
    if not v[:1].isdigit():
        # tag carries a name prefix (e.g. ios-jit-128.9955): take the
        # dotted-version part; if there is none, keep the current version
        m = re.search(r"(\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.-]+)?)", v)
        return m.group(1) if m else current_version
    return v


def numeric_version(v):
    m = re.match(r"^(\d+(?:\.\d+)*)", v)
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def main():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps.json")
    with open(path, encoding="utf-8") as f:
        source = json.load(f)

    source["name"] = SOURCE_NAME
    source["identifier"] = SOURCE_IDENTIFIER
    source["description"] = SOURCE_DESCRIPTION
    source["iconURL"] = SOURCE_ICON
    source["website"] = SOURCE_WEBSITE

    updated, unchanged, skipped = [], [], []
    for app in source["apps"]:
        name = app["name"]
        m = URL_RE.match(app.get("downloadURL", ""))
        if not m:
            skipped.append((name, "downloadURL is not a GitHub release URL"))
            continue
        owner, repo, cur_tag, cur_file = m.groups()
        try:
            if cur_tag in ("latest", "nightly"):
                # moving-tag channel: track that tag's release, not the
                # repository's latest stable release
                release = api(f"/repos/{owner}/{repo}/releases/tags/{cur_tag}")
            else:
                release = api(f"/repos/{owner}/{repo}/releases/latest")
        except urllib.error.HTTPError as e:
            skipped.append((name, f"latest release lookup HTTP {e.code}"))
            continue
        except Exception as e:  # network etc.: leave the app untouched
            skipped.append((name, f"latest release lookup failed: {e}"))
            continue
        asset, why = pick_asset(release.get("assets", []), cur_file)
        if asset is None:
            skipped.append((name, why))
            continue
        version = version_from(release["tag_name"], asset["name"],
                               app["version"], release.get("name") or "")
        if asset["browser_download_url"] == app["downloadURL"]:
            version = app["version"]  # same file: keep the curated version string
        new_num, cur_num = numeric_version(version), numeric_version(app["version"])
        if new_num and cur_num and new_num < cur_num:
            skipped.append((name, f"latest tag version {version} is older than {app['version']}"))
            continue
        date = release.get("published_at") or app["versionDate"]
        url = asset["browser_download_url"]
        size = asset["size"]
        cur = app["versions"][0]
        if (version == app["version"] and url == app["downloadURL"]
                and size == app["size"]
                and version == cur["version"] and url == cur["downloadURL"]
                and size == cur["size"] and date == cur["date"]):
            unchanged.append(name)
            continue
        cur["version"] = version
        cur["date"] = date
        cur["downloadURL"] = url
        cur["size"] = size
        app["version"] = version
        app["versionDate"] = date
        app["downloadURL"] = url
        app["size"] = size
        updated.append((name, version, why))

    source = strip_gh_proxy(source)

    # stable top-level key order
    ordered = {}
    for key in ("name", "identifier", "subtitle", "description",
                "iconURL", "website", "apps", "news"):
        if key in source:
            ordered[key] = source[key]
    for key, value in source.items():
        ordered.setdefault(key, value)

    text = json.dumps(ordered, ensure_ascii=False, indent=2) + "\n"
    with open(path, encoding="utf-8") as f:
        old = f.read()
    if text != old:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print("apps.json rewritten")
    else:
        print("apps.json unchanged")

    print(f"updated {len(updated)}, unchanged {len(unchanged)}, skipped {len(skipped)}")
    for name, version, why in updated:
        print(f"  updated: {name} -> {version} ({why})")
    for name, why in skipped:
        print(f"  skipped: {name} ({why})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
