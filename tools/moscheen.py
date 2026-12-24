#!/usr/bin/env python3
"""Moscheen und Gebetsraeume aus OpenStreetMap fuer die Karte in Vaktin Nuru.

Fragt je Land die Overpass-Schnittstelle ab und schreibt eine kompakte Datei
moscheen.json, die die App herunterlaedt und auf dem Handy speichert.

Daten: (c) OpenStreetMap-Mitwirkende, Open Database License (ODbL).
"""
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "moscheen.json")

# Laender, in denen die Karte Eintraege zeigt. Ein weiteres Land ist eine Zeile.
COUNTRIES = ["DE", "AT", "CH", "NL", "BE", "LU"]

ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
USER_AGENT = "VaktinNuru-Moscheen/1.0 (+https://github.com/UNQC/namaz-vakti-inhalt)"

# Kartenstil, ohne App-Update umstellbar
MAP = {
    "style": "https://tiles.openfreemap.org/styles/liberty",
    "styleDark": "https://tiles.openfreemap.org/styles/dark",
}

QUERY = """[out:json][timeout:240];
area["ISO3166-1"="%s"][admin_level=2]->.a;
nwr["amenity"="place_of_worship"]["religion"="muslim"](area.a);
out center tags;
"""

PRAYER_ROOM = re.compile(
    r"gebetsraum|gebetsr\u00e4ume|mescid|mescit|musalla|mussalla|prayer room|raum der stille|andachtsraum|bidruimte|gebedsruimte|salle de pri\u00e8re",
    re.IGNORECASE,
)
# Namen wie "Mescid-i Aksa Camii" sind Moscheen, auch wenn "Mescid" darin vorkommt
MOSQUE = re.compile(r"camii|cami\b|moschee|mosque|moskee|mosqu\u00e9e|masjid|d\u017eamija|xhamia", re.IGNORECASE)
YES = {"yes", "designated", "separate", "only", "true", "1"}
NO = {"no", "false", "0"}


def log(text):
    print(text, flush=True)


def overpass(country):
    """Antwort einer Overpass-Abfrage als Liste von Elementen, oder None bei Fehlern."""
    body = urllib.parse.urlencode({"data": QUERY % country}).encode()
    for attempt in range(3):
        for endpoint in ENDPOINTS:
            request = urllib.request.Request(endpoint, data=body, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=300) as response:
                    data = json.loads(response.read().decode("utf-8"))
                remark = data.get("remark", "")
                if "error" in remark.lower() or "timed out" in remark.lower():
                    log(f"  {country}: {endpoint} meldet: {remark[:120]}")
                    continue
                return data.get("elements", [])
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as error:
                log(f"  {country}: {endpoint} nicht erreichbar ({error})")
        time.sleep(20 * (attempt + 1))
    return None


def clean(value, limit=120):
    value = re.sub(r"\s+", " ", (value or "")).strip()
    return value[:limit]


def flag(tags, *keys):
    """1 = ja, 0 = nein, None = unbekannt."""
    for key in keys:
        value = (tags.get(key) or "").strip().lower()
        if value in YES:
            return 1
        if value in NO:
            return 0
    return None


def website(tags):
    url = clean(tags.get("website") or tags.get("contact:website") or tags.get("url"), 200)
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url
    return url if re.match(r"^https?://[^\s/]+\.[^\s]+$", url) else ""


def phone(tags):
    value = clean(tags.get("phone") or tags.get("contact:phone") or tags.get("contact:mobile"), 60)
    value = value.split(";")[0].strip()
    return value if re.match(r"^[+0-9][0-9 ()/\-.]{5,}$", value) else ""


def place(element):
    tags = element.get("tags") or {}
    lat = element.get("lat") or (element.get("center") or {}).get("lat")
    lon = element.get("lon") or (element.get("center") or {}).get("lon")
    if lat is None or lon is None:
        return None
    # Geschlossene oder nur geplante Orte auslassen
    if tags.get("disused") == "yes" or tags.get("abandoned") == "yes" or tags.get("construction"):
        return None
    name = clean(tags.get("name") or tags.get("name:de") or tags.get("official_name") or tags.get("name:tr"))
    # Cemevi (alevitisch) sind keine Moscheen und gehoeren nicht auf diese Karte
    if "alevi" in (tags.get("denomination") or "").lower() or "cemevi" in name.lower():
        return None
    room = (bool(PRAYER_ROOM.search(name)) and not MOSQUE.search(name)) or tags.get("place_of_worship") in ("prayer_room", "musalla")
    street = clean(" ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x), 80)
    entry = {
        "i": element["type"][0] + str(element["id"]),
        "la": round(float(lat), 5),
        "lo": round(float(lon), 5),
        "n": name,
        "t": 2 if room else 1,
    }
    optional = {
        "s": street,
        "p": clean(tags.get("addr:postcode"), 12),
        "c": clean(tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:village"), 60),
        "ph": phone(tags),
        "w": website(tags),
        "d": clean(tags.get("denomination"), 30).lower(),
    }
    entry.update({k: v for k, v in optional.items() if v})
    women = flag(tags, "female", "women", "prayer_room:female", "female:prayer_room")
    wudu = flag(tags, "wudu", "ablution", "ablutions")
    if women is not None:
        entry["f"] = women
    if wudu is not None:
        entry["wu"] = wudu
    wheelchair = (tags.get("wheelchair") or "").lower()
    if wheelchair in ("yes", "limited", "no"):
        entry["wc"] = {"yes": 2, "limited": 1, "no": 0}[wheelchair]
    return entry


def metres(a, b):
    lat = math.radians((a["la"] + b["la"]) / 2)
    dx = math.radians(b["lo"] - a["lo"]) * math.cos(lat) * 6371000
    dy = math.radians(b["la"] - a["la"]) * 6371000
    return math.hypot(dx, dy)


def dedupe(places):
    """Derselbe Ort ist in OSM manchmal als Punkt und als Gebaeude erfasst: den ausfuehrlicheren behalten."""
    grid = {}
    kept = []
    for entry in sorted(places, key=lambda e: (-len(e), e["i"])):
        cell = (int(entry["la"] * 1000), int(entry["lo"] * 1000))
        duplicate = False
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for other in grid.get((cell[0] + dy, cell[1] + dx), []):
                    same_name = not entry["n"] or not other["n"] or entry["n"].lower() == other["n"].lower()
                    if same_name and metres(entry, other) < 40:
                        duplicate = True
        if not duplicate:
            grid.setdefault(cell, []).append(entry)
            kept.append(entry)
    return sorted(kept, key=lambda e: e["i"])


OWN = os.path.join(ROOT, "moscheen-eigene.json")
OWN_ID = re.compile(r"^e\d{1,6}$")
OWN_KEY = "eigene"


def geocode(entry):
    """Koordinaten zu einer Adresse aus OpenStreetMap-Suchdiensten, oder None."""
    street, postcode, city = entry.get("s", ""), entry.get("p", ""), entry.get("c", "")
    country = (entry.get("land") or "DE").lower()
    if not street or not city:
        return None
    structured = urllib.parse.urlencode({
        "street": street, "city": city, "postalcode": postcode, "countrycodes": country,
        "format": "jsonv2", "limit": 1,
    })
    freeform = urllib.parse.urlencode({"q": f"{street}, {postcode} {city}", "limit": 1})
    attempts = [
        ("https://nominatim.openstreetmap.org/search?" + structured, lambda d: (log(f"  Treffer der Adresssuche: {d[0].get('addresstype')} / {d[0].get('type')} / {d[0].get('display_name', '')[:90]}") or (float(d[0]["lat"]), float(d[0]["lon"]))) if d else None),
        ("https://photon.komoot.io/api/?" + freeform, lambda d: tuple(reversed(d["features"][0]["geometry"]["coordinates"])) if d.get("features") else None),
    ]
    for url, pick in attempts:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "de"})
            with urllib.request.urlopen(request, timeout=30) as response:
                found = pick(json.loads(response.read().decode("utf-8")))
            time.sleep(1.5)
            if found and -90 <= found[0] <= 90 and -180 <= found[1] <= 180:
                return round(float(found[0]), 5), round(float(found[1]), 5)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError, KeyError, IndexError, TypeError) as error:
            log(f"  Adresssuche fehlgeschlagen ({error})")
    return None


def own_places():
    """Eigene Eintraege lesen, fehlende Koordinaten ergaenzen und in der Datei festhalten."""
    if not os.path.exists(OWN):
        return []
    with open(OWN, encoding="utf-8") as handle:
        data = json.load(handle)
    changed = False
    places = []
    seen = set()
    for raw in data.get("orte", []):
        ident = str(raw.get("i", ""))
        if not OWN_ID.match(ident) or ident in seen:
            log(f"  eigener Eintrag ohne gueltige Kennung uebersprungen: {raw.get('n', '')}")
            continue
        seen.add(ident)
        if raw.get("la") is None or raw.get("lo") is None:
            found = geocode(raw)
            if not found:
                log(f"  {ident}: keine Koordinaten zur Adresse gefunden, Eintrag bleibt vorerst aus der Karte")
                continue
            raw["la"], raw["lo"] = found
            changed = True
            log(f"  {ident}: Koordinaten {found[0]}, {found[1]} aus der Adresse ermittelt")
        entry = {"i": ident, "la": round(float(raw["la"]), 5), "lo": round(float(raw["lo"]), 5), "n": clean(raw.get("n")), "t": 2 if raw.get("t") == 2 else 1}
        for key, limit in (("s", 80), ("p", 12), ("c", 60), ("ph", 60), ("w", 200), ("d", 30)):
            value = clean(str(raw.get(key) or ""), limit)
            if value:
                entry[key] = value
        for key, top in (("f", 1), ("wu", 1), ("wc", 2)):
            if isinstance(raw.get(key), int) and 0 <= raw[key] <= top:
                entry[key] = raw[key]
        places.append(entry)
    if changed:
        with open(OWN, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    return places


def main():
    previous = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as handle:
                previous = json.load(handle).get("places", {})
        except (ValueError, OSError):
            previous = {}

    result = {}
    fresh = 0
    for country in COUNTRIES:
        log(f"{country}: Abfrage laeuft")
        elements = overpass(country)
        old = previous.get(country, [])
        if elements is None:
            log(f"  {country}: keine Antwort, bisherige {len(old)} Eintraege bleiben")
            result[country] = old
            continue
        places = dedupe([p for p in (place(e) for e in elements) if p])
        # Schutz vor abgeschnittenen Antworten
        if old and len(places) < 0.6 * len(old):
            log(f"  {country}: nur {len(places)} statt bisher {len(old)}, bisherige Eintraege bleiben")
            result[country] = old
            continue
        log(f"  {country}: {len(places)} Orte ({len(elements)} OSM-Elemente)")
        result[country] = places
        fresh += 1
        time.sleep(5)

    # Eigene Eintraege: gehen vor, ein OSM-Eintrag am selben Ort (bis 50 m) entfaellt
    own = own_places()
    if own:
        for country in list(result):
            result[country] = [p for p in result[country] if all(metres(p, mine) >= 50 for mine in own)]
        log(f"Eigene Eintraege: {len(own)}")
    result[OWN_KEY] = own
    own_changed = own != previous.get(OWN_KEY, [])

    total = sum(len(v) for v in result.values())
    if total == 0:
        log("Keine Daten erhalten, Datei bleibt unveraendert.")
        sys.exit(1 if not previous else 0)

    if fresh == 0 and not own_changed:
        log("Kein Land konnte aktualisiert werden, Datei bleibt unveraendert.")
        sys.exit(0)

    data = {
        "v": 1,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "source": "OpenStreetMap-Mitwirkende, ODbL",
        "map": MAP,
        "count": total,
        "places": result,
    }
    # Ein Ort je Zeile: die Datei bleibt klein und Aenderungen sind im Verlauf lesbar
    dump = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    head = {k: v for k, v in data.items() if k != "places"}
    blocks = []
    for country, places in result.items():
        rows = ",\n".join(dump(p) for p in places)
        blocks.append(f"{dump(country)}:[\n{rows}\n]")
    with open(OUT, "w", encoding="utf-8") as handle:
        handle.write(dump(head)[:-1] + ',"places":{\n' + ",\n".join(blocks) + "\n}}\n")
    log(f"Fertig: {total} Orte in {len(result)} Laendern, {os.path.getsize(OUT) // 1024} KB")


if __name__ == "__main__":
    main()
