#!/usr/bin/env python3
"""
Website-Checker
===============
Prueft alle Aufgaben aus config.json und schickt bei Aenderungen eine
Push-Nachricht ueber ntfy. Laeuft in GitHub Actions
(siehe .github/workflows/hostel-checker.yml), bedient wird es ueber die
Steuerseite in docs/.

Aufgabentypen
- "website":     meldet, wenn sich der sichtbare Text einer Seite (oder eines
                 Bereichs per CSS-Selektor) aendert.
- "hostelworld": meldet, wenn auf Hostelworld fuer einen Zeitraum ein Bett frei wird.

ntfy-Themen
Das Secret NTFY_TOPIC ist das Basisthema. Jede Aufgabe meldet an
"<Basisthema>-<topic_suffix>", bei leerem topic_suffix an das Basisthema selbst.
So stehen keine Themen im oeffentlichen Repo.
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sys
import traceback
import urllib.request
from pathlib import Path

CONFIG_FILE = Path("config.json")
STATE_FILE = Path("state.json")
DEBUG_DIR = Path("debug")
COMMIT_MSG_FILE = Path(os.environ.get("COMMIT_MSG_FILE", "commit_msg.txt"))

NTFY_BASE = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
TEST_PUSH = os.environ.get("TEST_PUSH", "").lower() == "true"
ONLY_TASK = os.environ.get("ONLY_TASK", "").strip()
FAILS_BEFORE_ALERT = int(os.environ.get("FAILS_BEFORE_ALERT", "3"))
MAX_TEXT = 20_000  # gespeicherter Seitentext je Aufgabe (Zeichen)

BLOCK_PATTERNS = [
    r"access denied", r"zugriff verweigert", r"captcha", r"verify you are (a )?human",
    r"are you a robot", r"just a moment", r"unusual traffic", r"request blocked",
]
SOLD_OUT_PATTERNS = [
    r"ausgebucht", r"keine verfügbarkeit", r"nicht verfügbar", r"keine (freien )?(betten|zimmer)",
    r"sold out", r"no availability", r"fully booked", r"not available",
]


# --- Allgemeines ------------------------------------------------------------
def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp() -> str:
    return now().isoformat(timespec="seconds")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def topic_for(task: dict) -> str:
    if not NTFY_BASE:
        return ""
    suffix = str(task.get("topic_suffix") or "").strip()
    return f"{NTFY_BASE}-{suffix}" if suffix else NTFY_BASE


def notify(task: dict, title: str, message: str, priority: int = 3, tags=None, click=None, actions=None) -> bool:
    topic = topic_for(task)
    if not topic:
        print("WARNUNG: Secret NTFY_TOPIC fehlt, keine Push-Nachricht gesendet.")
        return False
    payload = {"topic": topic, "title": title, "message": message, "priority": priority}
    if tags:
        payload["tags"] = tags
    if click:
        payload["click"] = click
    if actions:
        payload["actions"] = actions
    req = urllib.request.Request(
        NTFY_SERVER + "/", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"Push gesendet (HTTP {resp.status}): {title}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Push fehlgeschlagen: {exc}")
        return False


# --- Aufgaben-Helfer --------------------------------------------------------
def task_name(task: dict) -> str:
    return str(task.get("name") or task.get("id") or "Aufgabe")


def hw_base(task: dict) -> str:
    return str(task.get("hostel_url") or "").split("?")[0].split("#")[0]


def hw_url(task: dict) -> str:
    return f"{hw_base(task)}?from={task['check_in']}&to={task['check_out']}&guests={int(task.get('guests', 1))}"


def hw_label(task: dict) -> str:
    ci = dt.date.fromisoformat(task["check_in"])
    co = dt.date.fromisoformat(task["check_out"])
    g = int(task.get("guests", 1))
    return f"{ci:%d.%m.}–{co:%d.%m.%Y}, {g} {'Person' if g == 1 else 'Personen'}"


def task_url(task: dict) -> str:
    return hw_url(task) if task.get("type") == "hostelworld" else str(task.get("url") or "")


def task_key(task: dict) -> str:
    """Aendert sich der Schluessel, wird der Status der Aufgabe neu aufgebaut."""
    if task.get("type") == "hostelworld":
        return f"{hw_base(task)}|{task.get('check_in')}|{task.get('check_out')}|{int(task.get('guests', 1))}"
    return f"web|{task.get('url')}|{task.get('selector') or ''}"


def is_expired(task: dict) -> bool:
    if task.get("type") != "hostelworld":
        return False
    try:
        return now().date() >= dt.date.fromisoformat(task["check_in"])
    except Exception:  # noqa: BLE001
        return False


def safe_id(task: dict) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", str(task.get("id") or "aufgabe"))[:40]


# --- Browser ----------------------------------------------------------------
def accept_cookies(page) -> None:
    for sel in ("#onetrust-accept-btn-handler", "#didomi-notice-agree-button", "button#accept-recommended-btn-handler"):
        try:
            page.click(sel, timeout=1_000)
            return
        except Exception:  # noqa: BLE001
            pass
    for name in ("Alle akzeptieren", "Alle Cookies akzeptieren", "Akzeptieren", "Zustimmen", "Accept all", "Accept All", "Accept"):
        try:
            button = page.get_by_role("button", name=name, exact=True)
            if button.count():
                button.first.click(timeout=1_500)
                return
        except Exception:  # noqa: BLE001
            pass


def open_page(browser, url: str, capture: bool = False):
    user_agent = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{browser.version} Safari/537.36"
    )
    context = browser.new_context(
        locale="de-DE", timezone_id="Europe/Berlin", user_agent=user_agent,
        viewport={"width": 1366, "height": 900},
    )
    context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
    page = context.new_page()
    responses = []
    if capture:
        page.on("response", lambda r: responses.append(r) if "availab" in r.url.lower() else None)
    main_response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    http_status = main_response.status if main_response else None
    accept_cookies(page)
    try:
        page.wait_for_load_state("networkidle", timeout=20_000)
    except Exception:  # noqa: BLE001
        pass
    page.wait_for_timeout(3_000)
    return context, page, http_status, responses


def save_debug(task: dict, page, text: str, extra=None) -> None:
    DEBUG_DIR.mkdir(exist_ok=True)
    base = DEBUG_DIR / safe_id(task)
    try:
        page.screenshot(path=f"{base}.png", full_page=True)
    except Exception:  # noqa: BLE001
        pass
    Path(f"{base}.txt").write_text(text or "", encoding="utf-8")
    if extra is not None:
        Path(f"{base}.json").write_text(json.dumps(extra, ensure_ascii=False, indent=2)[:5_000_000], encoding="utf-8")


def looks_blocked(http_status, text: str) -> bool:
    low = (text or "").lower()
    if http_status and http_status >= 400:
        return True
    return len(low) < 3_000 and any(re.search(p, low) for p in BLOCK_PATTERNS)


# --- Typ: Hostelworld -------------------------------------------------------
def find_room_blocks(obj, depth: int = 0):
    if depth > 8:
        return
    if isinstance(obj, dict):
        rooms = obj.get("rooms")
        if isinstance(rooms, dict) and any(k in rooms for k in ("dorms", "privates")):
            yield rooms
        for value in obj.values():
            yield from find_room_blocks(value, depth + 1)
    elif isinstance(obj, list):
        for value in obj:
            yield from find_room_blocks(value, depth + 1)


def is_bookable(room: dict) -> bool:
    for key in ("totalBedsAvailable", "bedsAvailable", "availableBeds", "numberOfBedsAvailable"):
        if key in room:
            try:
                return float(room[key]) > 0
            except (TypeError, ValueError):
                pass
    return True


def describe_room(room: dict) -> str:
    name = room.get("name") or room.get("roomTypeName") or room.get("description") or "Zimmer"
    price = None
    for key in ("lowestPricePerNight", "lowestPrice", "averagePrice", "price"):
        p = room.get(key)
        if isinstance(p, dict) and p.get("value") is not None:
            price = f"{p.get('value')} {p.get('currency', '')}".strip()
            break
        if isinstance(p, (int, float)) or (isinstance(p, str) and p):
            price = str(p)
            break
    return f"{name} (ab {price}/Nacht)" if price else str(name)


def evaluate_hostel(task: dict, api_payloads: list, page_text: str, http_status) -> dict:
    m = re.search(r"/(\d{3,})(?:[/?#]|$)", hw_base(task))
    prop = m.group(1) if m else None
    relevant = [p for p in api_payloads if prop and prop in p.get("url", "")] or api_payloads
    blocks = [b for p in relevant for b in find_room_blocks(p.get("data"))]
    if blocks:
        rooms = []
        for block in blocks:
            for kind in ("dorms", "privates"):
                for room in block.get(kind) or []:
                    if isinstance(room, dict) and is_bookable(room):
                        rooms.append(describe_room(room))
        rooms = list(dict.fromkeys(rooms))
        if rooms:
            return {"status": "available", "detail": "; ".join(rooms[:5])}
        return {"status": "sold_out", "detail": "Hostelworld meldet keine freien Zimmer."}
    if looks_blocked(http_status, page_text):
        return {"status": "error", "detail": f"Seite blockiert oder nicht erreichbar (HTTP {http_status})."}
    if any(re.search(p, (page_text or "").lower()) for p in SOLD_OUT_PATTERNS):
        return {"status": "sold_out", "detail": "Seite zeigt keine Verfügbarkeit."}
    return {"status": "error", "detail": "Verfügbarkeit nicht eindeutig erkennbar (Screenshot im Debug-Artefakt prüfen)."}


def check_hostel(browser, task: dict) -> dict:
    context, page, http_status, responses = open_page(browser, hw_url(task), capture=True)
    try:
        payloads = []
        for r in responses:
            try:
                if "json" in (r.headers.get("content-type") or "").lower():
                    payloads.append({"url": r.url, "status": r.status, "data": r.json()})
            except Exception as exc:  # noqa: BLE001
                print(f"Antwort nicht lesbar: {r.url}: {exc}")
        text = page.inner_text("body") if page.query_selector("body") else ""
        save_debug(task, page, text, payloads)
        return evaluate_hostel(task, payloads, text, http_status)
    finally:
        context.close()


def decide_hostel(task: dict, st: dict, result: dict):
    name, url, label = task_name(task), hw_url(task), hw_label(task)
    status, prev = result["status"], st.get("status")
    summary = None
    if status == "error":
        return fail(task, st, result, url)
    summary = recovered(task, st, result)
    if status == "available":
        last = st.get("last_alert")
        remind = int(task.get("remind_minutes", 60) or 0)
        due = prev != "available" or not last or (
            remind > 0 and (now() - dt.datetime.fromisoformat(last)).total_seconds() >= remind * 60)
        if due:
            notify(task, f"Bett frei: {name}" if prev != "available" else f"Immer noch frei: {name}",
                   f"{label}\n{result['detail']}\nTippen öffnet die Buchungsseite.",
                   priority=5, tags=["bed", "tada"], click=url,
                   actions=[{"action": "view", "label": "Jetzt buchen", "url": url}])
            st["last_alert"] = stamp()
        if prev != "available":
            summary = "Bett frei!"
    else:
        if prev == "available":
            notify(task, f"Wieder ausgebucht: {name}", label, priority=2, tags=["no_entry"])
            summary = "wieder ausgebucht"
        elif prev is None:
            notify(task, f"Aufgabe aktiv: {name}",
                   f"{label}: aktuell ausgebucht. Du bekommst eine Nachricht, sobald ein Bett frei wird.",
                   priority=2, tags=["eyes"], click=url)
            summary = "ausgebucht (Start)"
        st.pop("last_alert", None)
    if prev != status:
        st["since"] = stamp()
    st["status"], st["detail"] = status, result["detail"]
    return st, summary


# --- Typ: Website -----------------------------------------------------------
def normalize(text: str) -> str:
    lines = [re.sub(r"\s+", " ", line).strip() for line in (text or "").splitlines()]
    return "\n".join(line for line in lines if line)[:MAX_TEXT]


def check_website(browser, task: dict) -> dict:
    url = str(task.get("url") or "")
    if not url.startswith(("http://", "https://")):
        return {"status": "error", "detail": "Ungültige Adresse."}
    selector = str(task.get("selector") or "").strip()
    context, page, http_status, _ = open_page(browser, url)
    try:
        if selector:
            loc = page.locator(selector)
            if loc.count() == 0:
                text = page.inner_text("body") if page.query_selector("body") else ""
                save_debug(task, page, text)
                return {"status": "error", "detail": f"Bereich „{selector}“ nicht gefunden."}
            raw = "\n".join(loc.all_inner_texts())
        else:
            raw = page.inner_text("body") if page.query_selector("body") else ""
        text = normalize(raw)
        save_debug(task, page, text)
        if looks_blocked(http_status, text):
            return {"status": "error", "detail": f"Seite blockiert oder nicht erreichbar (HTTP {http_status})."}
        if not text:
            return {"status": "error", "detail": "Kein Text auf der Seite gefunden."}
        return {"status": "ok", "text": text, "detail": f"{len(text)} Zeichen gelesen"}
    finally:
        context.close()


def diff_summary(old: str, new: str):
    added, removed = [], []
    for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            added.append(line[1:].strip())
        elif line.startswith("-"):
            removed.append(line[1:].strip())
    return [a for a in added if a], [r for r in removed if r]


def short(text: str, n: int = 120) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def decide_website(task: dict, st: dict, result: dict):
    name, url = task_name(task), str(task.get("url") or "")
    if result["status"] == "error":
        return fail(task, st, result, url)
    summary = recovered(task, st, result)
    text = result["text"]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if not st.get("hash"):
        notify(task, f"Aufgabe aktiv: {name}",
               "Ausgangsstand gespeichert. Du bekommst eine Nachricht, sobald sich die Seite ändert.",
               priority=2, tags=["eyes"], click=url)
        st.update(hash=digest, text=text, since=stamp(), status="watching",
                  detail="Ausgangsstand gespeichert")
        return st, "Ausgangsstand gespeichert"
    if digest != st["hash"]:
        added, removed = diff_summary(st.get("text", ""), text)
        parts = [f"+ {short(a)}" for a in added[:4]] + [f"− {short(r)}" for r in removed[:3]]
        more = max(0, len(added) - 4) + max(0, len(removed) - 3)
        if more:
            parts.append(f"… und {more} weitere Zeilen")
        message = "\n".join(parts) or "Der Inhalt hat sich geändert."
        notify(task, f"Geändert: {name}", message[:1500], priority=4, tags=["bell"], click=url,
               actions=[{"action": "view", "label": "Seite öffnen", "url": url}])
        headline = short(added[0], 80) if added else (f"entfernt: {short(removed[0], 70)}" if removed else "Inhalt geändert")
        st.update(hash=digest, text=text, last_change=stamp(), status="changed", detail=headline,
                  changes=int(st.get("changes", 0)) + 1)
        return st, f"geändert ({headline})"
    return st, summary


# --- Gemeinsam: Fehler ------------------------------------------------------
def fail(task: dict, st: dict, result: dict, url: str):
    st["fail_count"] = int(st.get("fail_count", 0)) + 1
    st["error_detail"] = result["detail"]
    summary = None
    if st["fail_count"] >= FAILS_BEFORE_ALERT and not st.get("error_notified"):
        notify(task, f"Prüfung klappt nicht: {task_name(task)}",
               f"{st['fail_count']} Fehlversuche in Folge. {result['detail']}", priority=3, tags=["warning"], click=url)
        st["error_notified"] = True
        summary = f"Fehler ({result['detail']})"
    return st, summary


def recovered(task: dict, st: dict, result: dict):
    summary = None
    if st.get("error_notified"):
        notify(task, f"Läuft wieder: {task_name(task)}", result.get("detail", ""), priority=2, tags=["white_check_mark"])
        summary = "läuft wieder"
    st["fail_count"] = 0
    st["error_notified"] = False
    st.pop("error_detail", None)
    return summary


# --- Ablauf -----------------------------------------------------------------
def migrate(state: dict, tasks: list) -> dict:
    """Uebernimmt den Status aus der alten Ein-Hostel-Version."""
    if "tasks" in state:
        return state
    new = {"tasks": {}}
    old_key = state.get("config_key")
    for t in tasks:
        if t.get("type") == "hostelworld" and old_key and task_key(t) == old_key:
            old = {k: v for k, v in state.items() if k != "config_key"}
            new["tasks"][t["id"]] = {**old, "key": old_key}
    return new


def write_outputs(state: dict, summaries: list, results: dict, tasks: list) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if summaries:
        COMMIT_MSG_FILE.write_text("Status: " + " · ".join(summaries) + "\n", encoding="utf-8")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("## Website-Checker\n\n| Aufgabe | Ergebnis |\n|---|---|\n")
            for t in tasks:
                r = results.get(t.get("id"))
                fh.write(f"| {task_name(t)} | {r['status'] + ': ' + r.get('detail', '') if r else 'übersprungen'} |\n")


def main() -> int:
    cfg = load_json(CONFIG_FILE, {})
    tasks = [t for t in cfg.get("tasks", []) if isinstance(t, dict) and t.get("id")]
    state = migrate(load_json(STATE_FILE, {}), tasks)
    tstates = state.setdefault("tasks", {})
    ids = {t["id"] for t in tasks}
    for k in list(tstates):
        if k not in ids:
            del tstates[k]

    selected = [t for t in tasks if not ONLY_TASK or t["id"] == ONLY_TASK]
    if TEST_PUSH:
        for t in selected:
            notify(t, f"Test: {task_name(t)}", "Push funktioniert. Diese Nachricht kam über GitHub vom Website-Checker.",
                   priority=3, tags=["test_tube"], click=task_url(t) or None)

    runnable = [t for t in selected if t.get("active", True) and not is_expired(t)]
    summaries, results = [], {}
    if runnable:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
            for t in runnable:
                st = tstates.get(t["id"]) or {}
                key = task_key(t)
                if st.get("key") != key:
                    st = {"key": key}
                try:
                    result = check_hostel(browser, t) if t.get("type") == "hostelworld" else check_website(browser, t)
                except Exception as exc:  # noqa: BLE001
                    traceback.print_exc()
                    result = {"status": "error", "detail": f"Technischer Fehler: {type(exc).__name__}: {exc}"[:300]}
                print(f"[{t['id']}] {result['status']}: {result.get('detail', '')}")
                results[t["id"]] = result
                decide = decide_hostel if t.get("type") == "hostelworld" else decide_website
                st, summary = decide(t, st, result)
                st["key"] = key
                tstates[t["id"]] = st
                if summary:
                    summaries.append(f"{task_name(t)} → {summary}")
            browser.close()

    write_outputs(state, summaries, results, tasks)
    return 0  # Fehler meldet ntfy, nicht GitHub per Mail


if __name__ == "__main__":
    sys.exit(main())
