"""Read manually exported Stats4Bets match sheets from PDF text."""
import re
import unicodedata
from datetime import datetime

import pymupdf

NUMBER = r"\d+(?:[.,]\d+)?"
COLOR = r"VE|GI|VI|RO"
METHODS = {
    "1X2": "flag_1x2",
    "Over 1.5": "flag_over_15",
    "Over 2.5": "flag_over_25",
    "Under 2.5": "flag_under_25",
    "Under 3.5": "flag_under_35",
    "Multigol 1-3": "flag_multigol_13",
    "Multigol 1-4": "flag_multigol_14",
    "Formula 4": "flag_formula4",
    "Easy Over": "flag_easy_over",
    "Super Over": "flag_super_over",
}


def _number(value):
    return float(value.replace(",", "."))


def _read_sheet(sheet):
    evaluation = re.search(
        r"(?:VALUTAZIONE\s+I\.A\.|^I\.A\.[ \t]+45°[ \t]+SERIE[ \t]+MINUTI(?:[ \t]+BOMBER)?[ \t]*$)"
        r"(.*?)(?:XG\s*-|\bSTATS\b|\bFLBK\b|FLASHBACK)",
        sheet, re.I | re.S | re.M,
    )
    if not evaluation:
        raise ValueError("Tabella dei pronostici non leggibile.")
    prediction = re.search(r"^\s*Ottimo\s+1\b([^\n]*)", evaluation[1], re.I | re.M)
    if not prediction:
        return None

    heading = re.search(
        r"([^\n]+)\n\s*(\d{2}[-/]\d{2}[-/]\d{2,4})\s*\n\s*"
        r"(\d{1,2}:\d{2})\s*\n[ \t]*([^\n]+)(?:\n[ \t]*([^\n]*))?",
        sheet,
    )
    if not heading:
        raise ValueError("Data, ora o campionato non leggibili.")
    teams = re.split(r"\s{2,}", heading[1].strip())
    if len(teams) != 2:
        raise ValueError("Squadre non separabili nel PDF.")
    date = heading[2].replace("/", "-")
    day, month, year = date.split("-")
    if len(year) == 2:
        year = "20" + year
    date = datetime.strptime(f"{day}-{month}-{year}", "%d-%m-%Y").date().isoformat()
    kick_off = datetime.strptime(heading[3], "%H:%M").strftime("%H:%M")
    round_name = (heading[5] or "").strip()
    if re.match(r"Ultima\b|Non iniziata\b|Terminata\b", round_name, re.I):
        round_name = ""

    record = dict(date=date, time=kick_off, league=heading[4].strip(),
                  round_name=round_name, match_name=" - ".join(teams),
                  market="1X2", pick="1", selected_by_ale="Ottimo 1", stake=20.0)

    flat = " ".join(sheet.split())
    odds = {
        "fair_odds": r"QUOTA\s+(?:REALE|COPPE)\s+ALLIBRATA",
        "opening_odds": r"QUOTA\s+INIZIALE",
        "current_odds": r"QUOTA\s+ATTUALE",
        "allibramento_avg": r"ALLIBRAMENTO\s+MEDIO",
    }
    for field, label in odds.items():
        value = re.search(rf"\b{label}\s+({NUMBER})\b", flat, re.I)
        record[field] = _number(value[1]) if value else None
    record["played_odds"] = record["current_odds"]

    probabilities = re.search(
        rf"PROBABILIT[AÀ]['’]?\s+1X2\s+1\s+X\s+2\s+"
        rf"({NUMBER})%\s+({NUMBER})%\s+({NUMBER})%", flat, re.I,
    )
    for index, field in enumerate(("prob_1", "prob_x", "prob_2"), 1):
        record[field] = _number(probabilities[index]) if probabilities else None

    indicators = {
        "flbk": "FLBK", "c_fb": r"C\.\s*FB\.", "qra_qa": "QRA/QA",
        "qi_qa": "QI/QA", "allb": "ALLB", "mtr": "MTR", "scl": "SCL", "cal": "CAL",
    }
    for field, label in indicators.items():
        value = re.search(rf"\b{label}\s+({COLOR})\b", flat, re.I)
        record[field] = value[1].upper() if value else ""
    count = re.search(r"\b(\d+)\s+C\.\s*AFF\.", flat, re.I)
    record["c_aff_count"] = int(count[1]) if count else None
    for field, label in {
        "c_aff": rf"\b({COLOR})\s+C\.\s*FB\.",
        "status": rf"QI/QA\s+(?:{COLOR})\s+({COLOR})\b|STATUS\s+({COLOR})\b",
    }.items():
        value = re.search(label, flat, re.I)
        record[field] = next(v for v in value.groups() if v).upper() if value else ""
    margin = re.search(rf"\bALLIBRAMENTO\s+({NUMBER})(?:\s+\1)*\s+({COLOR})\b", flat, re.I)
    record["allibramento_value"] = _number(margin[1]) if margin else None
    record["allibramento_color"] = margin[2].upper() if margin else ""

    method_rows = evaluation[1].split("DA ALE", 1)[-1]
    method_text = " ".join(
        re.split(r"\bOttimo\s+1\b", method_rows, maxsplit=1, flags=re.I)
    )
    method_text = re.sub(r"\s+", " ", method_text).replace(",", ".")
    wrapped_end = re.search(r"^[ \t]*([34])[ \t]*$", method_rows, re.M)
    if wrapped_end:
        method_text = re.sub(r"Multigol\s+1\s*[-–](?!\s*[34])",
                             f"Multigol 1-{wrapped_end[1]}", method_text, flags=re.I)

    wrapped_multigol = re.search(
        r"^[ \t]*Multigol[ \t]*\n[ \t]*Ottimo[ \t]+1\b[^\n]*\n[ \t]*1[ \t]*[-–][ \t]*([34])[ \t]*$",
        method_rows, re.I | re.M,
    )
    if wrapped_multigol:
        method_text += f" Multigol 1-{wrapped_multigol[1]}"

    methods = []
    for name, flag in METHODS.items():
        pattern = re.escape(name).replace(r"\-", r"\s*[-–]\s*")
        present = bool(re.search(rf"(?<!\w){pattern}(?!\w)", method_text, re.I))
        record[flag] = int(present)
        if present:
            methods.append(name)
    record["associated_method"] = " | ".join(methods)
    return record


def _page_text(page):
    # Older exports paint bold spans repeatedly within a fraction of a point.
    blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]
    spans = sorted(
        (span["bbox"][1], span["bbox"][0], span["bbox"][2], span["text"].strip())
        for block in blocks for line in block.get("lines", []) for span in line["spans"]
        if span["text"].strip()
    )
    lines = []
    for top, left, right, value in spans:
        if not lines or top - lines[-1][0] > 5:
            lines.append((top, []))
        line = lines[-1][1]
        if not any(value == previous and abs(left - start) < 2 for start, _, previous in line):
            line.append((left, right, value))

    rows = []
    team_spans = None
    for _, line in lines:
        end = 0
        parts = []
        for left, right, value in sorted(line):
            gap = left - end
            parts.append(("  " if gap > 12 else " ") + value)
            end = right
        row = "".join(parts).strip()
        if "STATISTICHE MATCH" in row:
            team_spans = ([], [])
            rows.append(row)
        elif team_spans is None:
            rows.append(row)
        elif re.fullmatch(r"\d{2}[-/]\d{2}[-/]\d{2,4}", row):
            if all(team_spans):
                rows.append("  ".join(" ".join(team) for team in team_spans))
            rows.append(row)
            team_spans = None
        else:
            for left, right, value in sorted(line):
                side = int((left + right) / 2 > page.rect.width / 2)
                if value not in team_spans[side]:
                    team_spans[side].append(value)
    return "\n".join(rows)


def read_match_pdf(data):
    with pymupdf.open(stream=data, filetype="pdf") as document:
        pages = "\n".join(_page_text(page) for page in document)
    sheets = re.split(r"(?:STATISTICHE[ \t]+MATCH[ \t]*)+", pages, flags=re.I)
    if len(sheets) == 1:
        raise ValueError("Nessuna scheda con testo selezionabile. Per una scansione usa uno screenshot.")
    records = []
    warnings = []
    for number, sheet in enumerate(sheets[1:], 1):
        try:
            record = _read_sheet(sheet)
        except ValueError as exc:
            warnings.append(f"Scheda {number}: {exc}")
            continue
        if record:
            records.append(record)
    return records, warnings


def match_key(record):
    def normalized(value):
        decomposed = unicodedata.normalize("NFKD", str(value or "").casefold())
        return re.sub(r"[\W_]+", "", "".join(c for c in decomposed if not unicodedata.combining(c)))

    return (
        normalized(record.get("date")),
        normalized(str(record.get("league") or "").removesuffix(" (*)")),
        normalized(record.get("match_name")),
    )
