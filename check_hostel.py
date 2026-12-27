#!/usr/bin/env python3
"""
Hostel-Checker
==============
Prueft, ob auf Hostelworld fuer einen Zeitraum ein Bett frei ist, und schickt
bei Aenderungen eine Push-Nachricht ueber ntfy aufs Handy.

Laeuft in GitHub Actions (siehe .github/workflows/hostel-checker.yml).
Einstellungen stehen in config.json (bearbeitbar ueber die Steuerseite in docs/).

Erkennung, in dieser Reihenfolge:
1. Die Antwort der Hostelworld-Schnittstelle, die die Seite beim Laden abruft
   (enthaelt freie Schlafsaele und Privatzimmer).
2. Fallback: der sichtbare Text der Seite ("ausgebucht", "nicht verfuegbar" ...).
Ist beides nicht eindeutig, gilt der Lauf als Fehler. Lieber eine Fehlermeldung
als ein falscher "Bett frei"-Alarm.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import traceback
import urllib.request
from pathlib import Path

# --- Einstellungen ----------------------------------------------------------
CONFIG_FILE = Path("config.json")
STATE_FILE = Path("state.json")
DEBUG_DIR = Path("debug")


def _load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"config.json nicht lesbar ({exc}), nutze Umgebungsvariablen.")
        return {}


CFG = _load_config()


def _get(key: str, env: str, default: str = "") -> str:
    value = CFG.get(key)
    if value is None or value == "":
        value = os.environ.get(env, default)
    return str(value)


HOSTEL_NAME = _get("hostel_name", "HOSTEL_NAME", "Hostel")
BASE_URL = _get("hostel_url", "HOSTEL_URL").split("?")[0].split("#")[0]
CHECK_IN = dt.date.fromisoformat(_get("check_in", "CHECK_IN"))
CHECK_OUT = dt.date.fromisoformat(_get("check_out", "CHECK_OUT"))
GUESTS = int(_get("guests", "GUESTS", "1"))
REMIND_MINUTES = int(_get("remind_minutes", "REMIND_MINUTES", "60"))  # 0 = keine Erinnerung
FAILS_BEFORE_ALERT = int(os.environ.get("FAILS_BEFORE_ALERT", "3"))   # Fehler in Folge bis Warnung
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
TEST_PUSH = os.environ.get("TEST_PUSH", "").lower() == "true"

HOSTEL_URL = f"{BASE_URL}?from={CHECK_IN}&to={CHECK_OUT}&guests={GUESTS}"
STAY_LABEL = f"{CHECK_IN:%d.%m.}–{CHECK_OUT:%d.%m.%Y}, {GUESTS} {'Person' if GUESTS == 1 else 'Personen'}"
CONFIG_KEY = f"{BASE_URL}|{CHECK_IN}|{CHECK_OUT}|{GUESTS}"

_m = re.search(r"/(\d{3,})(?:[/?#]|$)", BASE_URL)
PROPERTY_ID = _m.group(1) if _m else None

BLOCK_PATTERNS = [
    r"access denied", r"zugriff verweigert", r"captcha", r"verify you are (a )?human",
    r"are you a robot", r"just a moment", r"unusual traffic", r"request blocked",
]
SOLD_OUT_PATTERNS = [
    r"ausgebucht", r"keine verfügbarkeit", r"nicht verfügbar", r"keine (freien )?(betten|zimmer)",
    r"sold out", r"no availability", r"fully booked", r"not available",
]


# --- Hilfsfunktionen --------------------------------------------------------
def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def notify(title: str, message: str, priority: int = 3, tags=None, click=None, actions=None) -> bool:
    """Push ueber ntfy (JSON-Variante, damit Umlaute sauber ankommen)."""
    if not NTFY_TOPIC:
        print("WARNUNG: Secret NTFY_TOPIC fehlt, keine Push-Nachricht gesendet.")
        return False
    payload = {"topic": NTFY_TOPIC, "title": title, "message": message, "priority": priority}
    if tags:
        payload["tags"] = tags
    if click:
        payload["click"] = click
    if actions:
        payload["actions"] = actions
    req = urllib.request.Request(
        NTFY_SERVER + "/",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"Push gesendet (HTTP {resp.status}): {title}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Push fehlgeschlagen: {exc}")
        return False


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# --- Auswertung -------------------------------------------------------------
def find_room_blocks(obj, depth: int = 0):
    """Sucht in beliebigem JSON nach {"rooms": {"dorms": [...], "privates": [...]}}."""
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
    return True  # Zimmer steht in der Verfuegbarkeitsliste -> buchbar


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


def evaluate(api_payloads: list, page_text: str, http_status) -> dict:
    # Antworten zur richtigen Unterkunft bevorzugen
    relevant = [p for p in api_payloads if PROPERTY_ID and PROPERTY_ID in p.get("url", "")] or api_payloads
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
            return {"status": "available", "detail": "; ".join(rooms[:5]), "source": "api"}
        return {"status": "sold_out", "detail": "Hostelworld meldet keine freien Zimmer.", "source": "api"}

    text = (page_text or "").lower()
    if (http_status and http_status >= 400) or any(re.search(p, text) for p in BLOCK_PATTERNS):
        return {"status": "error", "detail": f"Seite blockiert oder nicht erreichbar (HTTP {http_status}).", "source": "page"}
    if any(re.search(p, text) for p in SOLD_OUT_PATTERNS):
        return {"status": "sold_out", "detail": "Seite zeigt keine Verfügbarkeit.", "source": "page"}
    return {
        "status": "error",
        "detail": "Verfügbarkeit nicht eindeutig erkennbar (Screenshot im Debug-Artefakt prüfen).",
        "source": "page",
    }


# --- Seite laden ------------------------------------------------------------
def accept_cookies(page) -> None:
    try:
        page.click("#onetrust-accept-btn-handler", timeout=2_000)
        return
    except Exception:  # noqa: BLE001
        pass
    for name in ("Alle akzeptieren", "Alle Cookies akzeptieren", "Akzeptieren", "Accept all", "Accept All", "Accept"):
        try:
            button = page.get_by_role("button", name=name, exact=True)
            if button.count():
                button.first.click(timeout=2_000)
                return
        except Exception:  # noqa: BLE001
            pass


def check() -> dict:
    from playwright.sync_api import sync_playwright

    DEBUG_DIR.mkdir(exist_ok=True)
    responses = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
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
        page.on("response", lambda r: responses.append(r) if "availab" in r.url.lower() else None)

        main_response = page.goto(HOSTEL_URL, wait_until="domcontentloaded", timeout=60_000)
        http_status = main_response.status if main_response else None
        accept_cookies(page)
        try:
            page.wait_for_load_state("networkidle", timeout=30_000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(4_000)

        payloads = []
        for r in responses:
            try:
                if "json" in (r.headers.get("content-type") or "").lower():
                    payloads.append({"url": r.url, "status": r.status, "data": r.json()})
            except Exception as exc:  # noqa: BLE001
                print(f"Antwort nicht lesbar: {r.url}: {exc}")

        page_text = page.inner_text("body") if page.query_selector("body") else ""
        try:
            page.screenshot(path=str(DEBUG_DIR / "seite.png"), full_page=True)
        except Exception:  # noqa: BLE001
            pass
        (DEBUG_DIR / "seitentext.txt").write_text(page_text, encoding="utf-8")
        (DEBUG_DIR / "api-antworten.json").write_text(
            json.dumps(payloads, ensure_ascii=False, indent=2)[:5_000_000], encoding="utf-8"
        )
        context.close()
        browser.close()

    print(f"HTTP {http_status}, {len(payloads)} Verfügbarkeits-Antwort(en) abgefangen")
    return evaluate(payloads, page_text, http_status)


# --- Entscheiden, wann gepusht wird -----------------------------------------
def decide_and_notify(state: dict, result: dict) -> dict:
    t = now()
    status = result["status"]
    prev = state.get("status")

    if status == "error":
        state["fail_count"] = state.get("fail_count", 0) + 1
        if state["fail_count"] >= FAILS_BEFORE_ALERT and not state.get("error_notified"):
            notify(
                "Hostel-Checker: Prüfung klappt nicht",
                f"{state['fail_count']} Fehlversuche in Folge. {result['detail']}\n"
                "Bis das behoben ist: bitte selbst auf Hostelworld nachsehen.",
                priority=3, tags=["warning"], click=HOSTEL_URL,
            )
            state["error_notified"] = True
        return state  # letzten bekannten Status behalten

    if state.get("error_notified"):
        notify("Hostel-Checker läuft wieder", f"Aktueller Stand: {result['detail']}", priority=2, tags=["white_check_mark"])
    state["fail_count"] = 0
    state["error_notified"] = False

    if status == "available":
        last = state.get("last_alert")
        due = (
            prev != "available"
            or not last
            or (REMIND_MINUTES > 0
                and (t - dt.datetime.fromisoformat(last)).total_seconds() >= REMIND_MINUTES * 60)
        )
        if due:
            title = f"Bett frei: {HOSTEL_NAME}" if prev != "available" else f"Immer noch frei: {HOSTEL_NAME}"
            notify(
                title,
                f"{STAY_LABEL}\n{result['detail']}\nTippen öffnet die Buchungsseite.",
                priority=5, tags=["bed", "tada"], click=HOSTEL_URL,
                actions=[{"action": "view", "label": "Jetzt buchen", "url": HOSTEL_URL}],
            )
            state["last_alert"] = t.isoformat(timespec="seconds")
    else:  # sold_out
        if prev == "available":
            notify(f"Wieder ausgebucht: {HOSTEL_NAME}", STAY_LABEL, priority=2, tags=["no_entry"])
        elif prev is None:
            notify(
                "Hostel-Checker ist aktiv",
                f"{HOSTEL_NAME}, {STAY_LABEL}: aktuell ausgebucht. Du bekommst eine Nachricht, sobald ein Bett frei wird.",
                priority=2, tags=["eyes"],
            )
        state.pop("last_alert", None)

    if prev != status:
        state["since"] = t.isoformat(timespec="seconds")
    state["status"] = status
    state["detail"] = result["detail"]
    return state


def write_summary(result: dict, state: dict) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    labels = {"available": "✅ Bett frei", "sold_out": "⛔ ausgebucht", "error": "⚠️ unklar / Fehler"}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"## {HOSTEL_NAME}: {labels.get(result['status'], result['status'])}\n\n")
        fh.write(f"- Zeitraum: {STAY_LABEL}\n- Details: {result['detail']}\n- Quelle: {result.get('source')}\n")
        fh.write(f"- Fehler in Folge: {state.get('fail_count', 0)}\n")


def main() -> int:
    if TEST_PUSH:
        notify(
            "Hostel-Checker: Test",
            f"Push funktioniert. Überwacht wird: {HOSTEL_NAME}, {STAY_LABEL}.",
            priority=3, tags=["test_tube"], click=HOSTEL_URL,
        )

    if now().date() >= CHECK_IN:
        print("Anreisedatum erreicht, keine Prüfung mehr. Workflow in GitHub deaktivieren.")
        return 0

    state = load_state()
    if state.get("config_key") != CONFIG_KEY:
        print("Einstellungen geändert oder erster Lauf: Status wird neu aufgebaut.")
        state = {"config_key": CONFIG_KEY}
    try:
        result = check()
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        result = {"status": "error", "detail": f"Technischer Fehler: {type(exc).__name__}: {exc}"[:300], "source": "exception"}

    print(json.dumps(result, ensure_ascii=False))
    state = decide_and_notify(state, result)
    save_state(state)
    write_summary(result, state)
    return 0  # Fehler meldet ntfy, nicht GitHub per Mail


if __name__ == "__main__":
    sys.exit(main())
