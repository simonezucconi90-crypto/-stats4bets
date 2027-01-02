import base64
import io
import json
import os
import sqlite3
import threading
import time
import math
import re
import hashlib
from datetime import datetime, timezone
from html import escape
from itertools import combinations

import pandas as pd
import numpy as np
import requests
import streamlit as st

st.set_page_config(page_title="Strategy Bet", page_icon="📊", layout="wide")

METHOD_COLUMNS = {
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

BASE_COLUMNS = [
    "id","date","time","league","match_name","round_name","market","pick",
    "selected_by_ale","associated_method","prob_1","prob_x","prob_2",
    "fair_odds","opening_odds","current_odds","c_aff","c_aff_count","flbk","c_fb",
    "qra_qa","qi_qa","allibramento_color","allibramento_value",
    "allibramento_avg","allb","mtr","scl","cal","status","stake",
    "played_odds","outcome","final_score","gross_return","profit"
]
ALL_COLUMNS = BASE_COLUMNS + list(METHOD_COLUMNS.values())

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS matches (
    id TEXT PRIMARY KEY,
    date TEXT,
    time TEXT,
    league TEXT,
    match_name TEXT,
    round_name TEXT,
    market TEXT,
    pick TEXT,
    selected_by_ale TEXT,
    associated_method TEXT,
    prob_1 REAL,
    prob_x REAL,
    prob_2 REAL,
    fair_odds REAL,
    opening_odds REAL,
    current_odds REAL,
    c_aff TEXT,
    c_aff_count INTEGER,
    flbk TEXT,
    c_fb TEXT,
    qra_qa TEXT,
    qi_qa TEXT,
    allibramento_color TEXT,
    allibramento_value REAL,
    allibramento_avg REAL,
    allb TEXT,
    mtr TEXT,
    scl TEXT,
    cal TEXT,
    status TEXT,
    stake REAL,
    played_odds REAL,
    outcome TEXT,
    final_score TEXT,
    gross_return REAL,
    profit REAL,
    flag_1x2 INTEGER DEFAULT 0,
    flag_over_15 INTEGER DEFAULT 0,
    flag_over_25 INTEGER DEFAULT 0,
    flag_under_25 INTEGER DEFAULT 0,
    flag_under_35 INTEGER DEFAULT 0,
    flag_multigol_13 INTEGER DEFAULT 0,
    flag_multigol_14 INTEGER DEFAULT 0,
    flag_formula4 INTEGER DEFAULT 0,
    flag_easy_over INTEGER DEFAULT 0,
    flag_super_over INTEGER DEFAULT 0
);
"""

def secret(name, default=""):
    try:
        if name in st.secrets:
            return st.secrets[name]
    except Exception:
        pass
    return os.getenv(name, default)


def github_configured():
    return all([
        secret("GITHUB_TOKEN"),
        secret("GITHUB_OWNER"),
        secret("GITHUB_REPO"),
        secret("GITHUB_WORKFLOW"),
    ])


def github_headers():
    return {
        "Accept": "application/vnd.github+json",
        "Authorization": f'Bearer {secret("GITHUB_TOKEN")}',
        "X-GitHub-Api-Version": "2022-11-28",
    }


def trigger_named_workflow(workflow_file):
    owner = secret("GITHUB_OWNER")
    repo = secret("GITHUB_REPO")
    url = (
        f"https://api.github.com/repos/{owner}/{repo}/actions/"
        f"workflows/{workflow_file}/dispatches"
    )
    response = requests.post(
        url,
        headers=github_headers(),
        json={"ref": "main"},
        timeout=30,
    )
    if response.status_code != 204:
        try:
            detail = response.json()
        except Exception:
            detail = response.text
        raise RuntimeError(
            f"GitHub ha risposto con errore {response.status_code}: {detail}"
        )


def latest_named_workflow_run(workflow_file):
    owner = secret("GITHUB_OWNER")
    repo = secret("GITHUB_REPO")
    url = (
        f"https://api.github.com/repos/{owner}/{repo}/actions/"
        f"workflows/{workflow_file}/runs"
    )
    response = requests.get(
        url,
        headers=github_headers(),
        params={"branch": "main", "per_page": 1},
        timeout=30,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f"Impossibile leggere lo stato del workflow: {response.status_code}"
        )
    runs = response.json().get("workflow_runs", [])
    return runs[0] if runs else None


def workflow_run_is_recent(run, max_hours=12):
    created_at = str((run or {}).get("created_at") or "").strip()
    if not created_at:
        return False
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - created).total_seconds() <= max_hours * 3600
    except Exception:
        return False


def workflow_status_message(run):
    status = str((run or {}).get("status") or "").strip().casefold()
    conclusion = str((run or {}).get("conclusion") or "").strip().casefold()
    if status != "completed":
        return "running"
    if conclusion == "success":
        return "success"
    return conclusion or "error"


@st.fragment(run_every=5)
def poll_results_workflow_status(previous_run_id=None):
    """Aggiorna soltanto il messaggio mentre GitHub lavora."""
    try:
        run = latest_named_workflow_run("results-update.yml")
    except Exception as exc:
        # Se il token GitHub è scaduto il pulsante usa il fallback diretto:
        # non mostriamo un falso allarme a ogni apertura della Home.
        if _github_auth_unavailable(exc):
            return
        st.warning(f"Non riesco a leggere lo stato della sessione: {exc}")
        return

    if not run or (previous_run_id and run.get("id") == previous_run_id):
        st.info(
            "⏳ Avvio della sessione in corso… Puoi uscire dall’app e tornare più tardi."
        )
        return

    state = workflow_status_message(run)
    if state == "running":
        st.info(
            "⏳ Aggiornamento risultati in corso… Puoi uscire dall’app: "
            "il lavoro continua sui server."
        )
        return

    st.session_state.pop("results_workflow_previous_id", None)
    st.session_state.pop("results_workflow_started_at", None)
    st.rerun()


def show_results_workflow_status():
    """Mostra anche dopo la riapertura dell'app se la sessione è finita."""
    try:
        run = latest_named_workflow_run("results-update.yml")
    except Exception as exc:
        # Se il token GitHub è scaduto il pulsante usa il fallback diretto:
        # non mostriamo un falso allarme a ogni apertura della Home.
        if _github_auth_unavailable(exc):
            return
        st.warning(f"Non riesco a leggere lo stato della sessione: {exc}")
        return

    previous_run_id = st.session_state.get("results_workflow_previous_id")
    waiting_for_new_run = (
        previous_run_id is not None
        and (not run or run.get("id") == previous_run_id)
    )
    state = workflow_status_message(run)

    if waiting_for_new_run or state == "running":
        poll_results_workflow_status(previous_run_id)
    elif run and workflow_run_is_recent(run):
        if state == "success":
            st.success(
                "✅ SESSIONE CONCLUSA — aggiornamento risultati terminato. "
                "I dati visualizzati qui sotto sono aggiornati."
            )
        else:
            st.error(
                f"❌ Sessione conclusa con errore ({state}). "
                "Riprova con Aggiorna risultati e profitti."
            )


def run_and_wait_named_workflow(workflow_file, timeout_seconds=150):
    previous = latest_named_workflow_run(workflow_file)
    previous_id = previous.get("id") if previous else None

    trigger_named_workflow(workflow_file)
    start = time.time()

    while time.time() - start < timeout_seconds:
        run = latest_named_workflow_run(workflow_file)
        if run and run.get("id") != previous_id:
            if run.get("status") == "completed":
                return {
                    "ok": run.get("conclusion") == "success",
                    "conclusion": run.get("conclusion"),
                    "url": run.get("html_url", ""),
                }
        time.sleep(5)

    return {"ok": False, "conclusion": "timeout", "url": ""}



def _github_auth_unavailable(exc):
    """Riconosce un token GitHub mancante, scaduto o revocato."""
    text = str(exc or "").casefold()
    return (
        "401" in text
        or "bad credentials" in text
        or "requires authentication" in text
    )


def run_results_update_directly():
    """
    Fallback indipendente da GitHub Actions.

    Usa le stesse credenziali Supabase dell'app e le fonti gratuite
    dell'aggiornatore. RAPIDAPI e FootballData restano facoltative.
    """
    required = ("SUPABASE_URL", "SUPABASE_KEY")
    for name in required + ("RAPIDAPI_KEY", "FOOTBALLDATA_IO_KEY"):
        value = secret(name)
        if value:
            os.environ[name] = str(value)

    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            "Mancano le credenziali Supabase necessarie: "
            + ", ".join(missing)
        )

    import importlib
    import update_results

    # Ricarica il modulo per usare sempre il codice più recente pubblicato.
    update_results = importlib.reload(update_results)
    update_results.main()



def run_collector_directly():
    """
    Fallback per Aggiorna partite, indipendente dal token GitHub.

    Avvia il browser automatico direttamente sul server Streamlit usando
    le credenziali già presenti nei Secrets dell'app.
    """
    required = (
        "STATS4BETS_USER",
        "STATS4BETS_PASSWORD",
        "SUPABASE_URL",
        "SUPABASE_KEY",
    )
    for name in required:
        value = secret(name)
        if value:
            os.environ[name] = str(value)

    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            "Mancano le credenziali o le impostazioni del database necessarie al raccoglitore diretto."
        )

    import importlib
    import subprocess
    import sys
    import collector

    collector = importlib.reload(collector)
    try:
        collector.main()
    except Exception as exc:
        text = str(exc).casefold()
        if "executable doesn't exist" not in text and "playwright install" not in text:
            raise
        # Streamlit Cloud non conserva sempre il browser Playwright:
        # se manca, lo installiamo una sola volta e ripartiamo.
        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            check=True,
            timeout=300,
        )
        collector.main()


def trigger_collector_workflow():
    owner = secret("GITHUB_OWNER")
    repo = secret("GITHUB_REPO")
    workflow = secret("GITHUB_WORKFLOW")
    url = f"https://api.github.com/repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches"
    response = requests.post(
        url,
        headers=github_headers(),
        json={"ref": "main"},
        timeout=30,
    )
    if response.status_code != 204:
        try:
            detail = response.json()
        except Exception:
            detail = response.text
        raise RuntimeError(
            f"GitHub ha risposto con errore {response.status_code}: {detail}"
        )


def latest_collector_run():
    owner = secret("GITHUB_OWNER")
    repo = secret("GITHUB_REPO")
    workflow = secret("GITHUB_WORKFLOW")
    url = f"https://api.github.com/repos/{owner}/{repo}/actions/workflows/{workflow}/runs"
    response = requests.get(
        url,
        headers=github_headers(),
        params={"branch": "main", "per_page": 1},
        timeout=30,
    )
    if response.status_code != 200:
        try:
            detail = response.json()
        except Exception:
            detail = response.text
        raise RuntimeError(
            f"Impossibile leggere lo stato del workflow ({response.status_code}): {detail}"
        )
    runs = response.json().get("workflow_runs", [])
    return runs[0] if runs else None


def wait_for_collector(previous_run_id=None, timeout_seconds=150, poll_seconds=5):
    """Aspetta esclusivamente la sessione avviata dal clic corrente."""
    start = time.time()

    while time.time() - start < timeout_seconds:
        run = latest_collector_run()
        if run and run.get("id") != previous_run_id:
            status = run.get("status")
            conclusion = run.get("conclusion")
            if status == "completed":
                return {
                    "ok": conclusion == "success",
                    "conclusion": conclusion,
                    "url": run.get("html_url", ""),
                }
        time.sleep(poll_seconds)

    return {"ok": False, "conclusion": "timeout", "url": ""}


def use_supabase():
    return bool(secret("SUPABASE_URL") and secret("SUPABASE_KEY"))

def supabase_client():
    from supabase import create_client
    return create_client(secret("SUPABASE_URL"), secret("SUPABASE_KEY"))

def sqlite_connection():
    con = sqlite3.connect("stats4bets.db")
    con.execute(CREATE_TABLE)
    return con

def storage_label():
    return "Supabase (persistente)" if use_supabase() else "SQLite locale (temporaneo sul cloud)"

def normalize_record(record):
    clean = {}
    for col in ALL_COLUMNS:
        value = record.get(col)
        if pd.isna(value) if not isinstance(value, (list, dict)) else False:
            value = None
        clean[col] = value
    return clean

def get_matches():
    if use_supabase():
        # Supabase/PostgREST restituisce al massimo 1.000 righe per richiesta.
        # Carichiamo tutte le pagine, altrimenti le partite più recenti spariscono
        # dall'app quando il database supera tale limite.
        client = supabase_client()
        rows = []
        page_size = 1000
        offset = 0

        while True:
            page = (
                client.table("matches")
                .select("*")
                .order("date")
                .order("time")
                .order("id")
                .range(offset, offset + page_size - 1)
                .execute()
                .data
                or []
            )
            rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size

        df = pd.DataFrame(rows)
        if df.empty:
            return pd.DataFrame(columns=ALL_COLUMNS)
        for col in ALL_COLUMNS:
            if col not in df.columns:
                df[col] = None
        return df[ALL_COLUMNS]
    with sqlite_connection() as con:
        return pd.read_sql_query("SELECT * FROM matches ORDER BY date,time,id", con)


def sort_matches_newest_first(df):
    """
    Ordina gli elenchi visibili con le partite più recenti in alto.

    Va usata soltanto per tabelle e menu mostrati all'utente:
    i calcoli temporali e i grafici cumulativi restano cronologici.
    """
    if df is None:
        return pd.DataFrame()
    if df.empty:
        return df.copy()

    out = df.copy()
    out["_display_sort_date"] = pd.to_datetime(
        out["date"], errors="coerce"
    )
    out["_display_sort_time"] = (
        out["time"].fillna("").astype(str)
    )
    out["_display_sort_id"] = (
        out["id"].fillna("").astype(str)
    )

    return (
        out.sort_values(
            [
                "_display_sort_date",
                "_display_sort_time",
                "_display_sort_id",
            ],
            ascending=[False, False, False],
            na_position="last",
        )
        .drop(
            columns=[
                "_display_sort_date",
                "_display_sort_time",
                "_display_sort_id",
            ],
            errors="ignore",
        )
    )


def next_id():
    df = get_matches()
    if df.empty:
        return "0001"
    nums = pd.to_numeric(df["id"], errors="coerce").dropna()
    return f"{int(nums.max() if not nums.empty else 0)+1:04d}"

def save_record(record):
    record = normalize_record(record)
    if use_supabase():
        supabase_client().table("matches").insert(record).execute()
    else:
        cols = list(record.keys())
        with sqlite_connection() as con:
            con.execute(
                f"INSERT INTO matches ({','.join(cols)}) VALUES ({','.join(['?']*len(cols))})",
                [record[c] for c in cols],
            )
            con.commit()

def update_record(match_id, values):
    # Tiene solo colonne valide e converte tutti i valori in tipi
    # compatibili con JSON/PostgREST/Supabase.
    clean_values = {}

    for key, value in values.items():
        if key not in ALL_COLUMNS:
            continue

        # pd.NA / NaN / NaT -> NULL su Supabase
        try:
            if pd.isna(value):
                value = None
        except Exception:
            pass

        # Tipi NumPy -> tipi Python standard
        if isinstance(value, np.generic):
            value = value.item()

        # Timestamp/date-like -> stringa ISO
        if isinstance(value, (pd.Timestamp, datetime)):
            value = value.isoformat()

        clean_values[key] = value

    if not clean_values:
        return

    if use_supabase():
        (
            supabase_client()
            .table("matches")
            .update(clean_values)
            .eq("id", str(match_id))
            .execute()
        )
    else:
        sets = ",".join([f"{k}=?" for k in clean_values])
        with sqlite_connection() as con:
            con.execute(
                f"UPDATE matches SET {sets} WHERE id=?",
                list(clean_values.values()) + [match_id],
            )
            con.commit()


def delete_record(match_id):
    if use_supabase():
        supabase_client().table("matches").delete().eq("id", match_id).execute()
    else:
        with sqlite_connection() as con:
            con.execute("DELETE FROM matches WHERE id=?", (match_id,))
            con.commit()

def blank_match():
    return {
        "id": next_id(),
        "date": datetime.today().strftime("%Y-%m-%d"),
        "time": "",
        "league": "",
        "match_name": "",
        "round_name": "",
        "market": "1X2",
        "pick": "1",
        "selected_by_ale": "Ottimo 1",
        "associated_method": "",
        "prob_1": 0.0,
        "prob_x": 0.0,
        "prob_2": 0.0,
        "fair_odds": 0.0,
        "opening_odds": 0.0,
        "current_odds": 0.0,
        "c_aff": "",
        "c_aff_count": None,
        "flbk": "",
        "c_fb": "",
        "qra_qa": "",
        "qi_qa": "",
        "allibramento_color": "",
        "allibramento_value": 0.0,
        "allibramento_avg": 0.0,
        "allb": "",
        "mtr": "",
        "scl": "",
        "cal": "",
        "status": "",
        "stake": 20.0,
        "played_odds": 0.0,
        "outcome": None,
        "final_score": None,
        "gross_return": None,
        "profit": None,
        **{col: 0 for col in METHOD_COLUMNS.values()},
    }

def parse_json_text(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text.strip())


def extract_file(uploaded):
    if uploaded.type == "application/pdf":
        raise RuntimeError("L'OCR gratuito legge immagini PNG/JPG/WEBP. Per un PDF salva uno screenshot della pagina.")

    from free_ocr import read_screenshot
    extracted, ocr_text = read_screenshot(uploaded.getvalue())

    data = blank_match()
    data.update(extracted)
    flags = extracted.get("method_flags", {})
    for label, column in METHOD_COLUMNS.items():
        data[column] = 1 if flags.get(label) else 0

    data["stake"] = 20.0
    data["played_odds"] = float(data.get("current_odds") or 0)
    data["_ocr_text"] = ocr_text
    return data

def summary(df):
    if df.empty:
        return dict(
            total=0, closed=0, wins=0, losses=0, win_rate=0,
            staked=0, profit=0, roi=0, avg_odds=0, avg_stake=0,
            avg_profit_per_bet=0, avg_profit_per_bet_pct=0,
        )
    closed = df[df["outcome"].isin(["V","P"])].copy()
    staked = pd.to_numeric(closed["stake"], errors="coerce").fillna(0).sum()
    profit = pd.to_numeric(closed["profit"], errors="coerce").fillna(0).sum()
    wins = int((closed["outcome"]=="V").sum())
    closed_count = len(closed)
    avg_stake = float(staked / closed_count) if closed_count else 0.0
    avg_profit_per_bet = (
        float(profit / closed_count) if closed_count else 0.0
    )
    avg_profit_per_bet_pct = (
        float(avg_profit_per_bet / avg_stake * 100)
        if avg_stake else 0.0
    )
    return {
        "total": len(df),
        "closed": closed_count,
        "wins": wins,
        "losses": int((closed["outcome"]=="P").sum()),
        "win_rate": wins/closed_count*100 if closed_count else 0,
        "staked": float(staked),
        "profit": float(profit),
        "roi": float(profit/staked*100) if staked else 0,
        "avg_odds": float(pd.to_numeric(closed["played_odds"], errors="coerce").mean()) if closed_count else 0,
        "avg_stake": avg_stake,
        "avg_profit_per_bet": avg_profit_per_bet,
        "avg_profit_per_bet_pct": avg_profit_per_bet_pct,
    }


def combo_table(df, min_sample=3, max_filters=3):
    closed = df[df["outcome"].isin(["V","P"])].copy()
    if closed.empty:
        return pd.DataFrame()

    dims = {}
    categorical = {
        "ALLB": "allibramento_color",
        "SCL": "scl",
        "MTR": "mtr",
        "C.AFF": "c_aff",
        "FLBK": "flbk",
        "C.FB": "c_fb",
        "QRA/QA": "qra_qa",
        "QI/QA": "qi_qa",
        "CAL": "cal",
        "STATUS": "status",
        "Campionato": "league",
    }

    for label, column in categorical.items():
        if column not in closed.columns:
            continue
        for value in closed[column].dropna().astype(str).unique():
            if value and value.lower() != "nan":
                dims[f"{label}={value}"] = (column, value)

    dims.update({label:(col,1) for label,col in METHOD_COLUMNS.items()})

    results = []
    items = list(dims.items())
    for size in range(1, max_filters + 1):
        for combo in combinations(items, size):
            cols = [spec[0] for _, spec in combo]
            if len(cols) != len(set(cols)):
                continue

            subset = closed.copy()
            for _, (column, value) in combo:
                subset = subset[subset[column] == value]

            if len(subset) < min_sample:
                continue

            s = summary(subset)
            reliability = min(1.0, s["closed"] / max(30, min_sample * 3))
            score = (s["roi"] * reliability) + ((s["profit"] / 20) * reliability)

            results.append({
                "Combinazione": " + ".join(label for label, _ in combo),
                "Partite": s["closed"],
                "Vinte": s["wins"],
                "Perse": s["losses"],
                "Win rate %": round(s["win_rate"], 2),
                "Quota media": round(s["avg_odds"], 2),
                "Profitto €": round(s["profit"], 2),
                "ROI %": round(s["roi"], 2),
                "Utile medio / giocata €": round(s["avg_profit_per_bet"], 2),
                "Rendimento medio su puntata %": round(s["avg_profit_per_bet_pct"], 2),
                "Affidabilità %": round(reliability * 100, 1),
                "Punteggio": round(score, 2),
            })

    if not results:
        return pd.DataFrame()

    return pd.DataFrame(results).sort_values(
        ["Punteggio", "Profitto €", "ROI %", "Partite"],
        ascending=[False, False, False, False]
    )


def apply_strategy_filters(df, filters, min_odds, max_odds, min_prob, max_prob):
    """
    Filtro manuale del Laboratorio.

    Usa la stessa normalizzazione del motore automatico:
    - stringhe ripulite dagli spazi;
    - quota = current_odds;
    - estremi inclusi.
    """
    filtered = df.copy()

    for column, values in filters.items():
        if values:
            wanted = {str(v).strip() for v in values}
            series = (
                filtered[column]
                .fillna("")
                .astype(str)
                .str.strip()
            )
            filtered = filtered[series.isin(wanted)]

    odds = pd.to_numeric(
        filtered["current_odds"],
        errors="coerce",
    )
    filtered = filtered[
        (odds >= float(min_odds))
        & (odds <= float(max_odds))
    ]

    probs = pd.to_numeric(
        filtered["prob_1"],
        errors="coerce",
    )
    filtered = filtered[
        (probs >= float(min_prob))
        & (probs <= float(max_prob))
    ]

    return filtered


def strategy_dataset_signature(df):
    """
    Firma del database usato dal motore.

    Se cambia una partita, un esito, una quota o un indicatore,
    cambia anche la firma e la classifica viene ricalcolata.
    """
    if df is None or df.empty:
        return "EMPTY"

    columns = [
        c for c in ALL_COLUMNS
        if c in df.columns
    ]

    stable = (
        df[columns]
        .copy()
        .sort_values(
            ["date", "time", "id"],
            na_position="last",
        )
        .fillna("")
        .astype(str)
    )

    raw = stable.to_csv(
        index=False,
        lineterminator="\n",
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


def strategy_engine_signature(
    df,
    min_sample,
    max_filters,
    top_n,
    validation_ratio,
):
    raw = "|".join([
        strategy_dataset_signature(df),
        str(int(min_sample)),
        str(int(max_filters)),
        str(int(top_n)),
        f"{float(validation_ratio):.6f}",
        str(AUTOMATIC_ODDS_RANGES),
        "diverse_odds_shortlist_v1",
    ])

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


def apply_generated_strategy_name(df, strategy_name):
    """
    Applica direttamente al database una strategia scritta dal motore,
    per esempio:

        MTR=VE + QI/QA=VE + Quota 1.20-1.70

    Serve a fare in modo che Strategia ufficiale, Classifica e Laboratorio
    lavorino sullo stesso identico insieme di partite.
    """
    if df is None or df.empty or not strategy_name:
        return pd.DataFrame(
            columns=df.columns if df is not None else []
        )

    filtered = add_strategy_derived_columns(df.copy())

    categorical_prefixes = {
        "ALLB colore=": "allibramento_color",
        "ALLB indicatore=": "allb",
        "MTR=": "mtr",
        "SCL=": "scl",
        "CAL=": "cal",
        "STATUS=": "status",
        "C.AFF.=": "c_aff",
        "FLBK=": "flbk",
        "C.FB.=": "c_fb",
        "QRA/QA=": "qra_qa",
        "QI/QA=": "qi_qa",
        "Campionato=": "league",
    }

    conditions = [
        part.strip()
        for part in str(strategy_name).split(" + ")
        if part.strip()
    ]

    for condition in conditions:
        handled = False

        for prefix, column in categorical_prefixes.items():
            if condition.startswith(prefix):
                value = condition[len(prefix):].strip()
                series = (
                    filtered[column]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                )
                filtered = filtered[
                    series == value
                ]
                handled = True
                break

        if handled:
            continue

        quota_match = re.fullmatch(
            r"Quota\s+([0-9]+(?:\.[0-9]+)?)-([0-9]+(?:\.[0-9]+)?)",
            condition,
        )
        if quota_match:
            low = float(quota_match.group(1))
            high = float(quota_match.group(2))
            odds = pd.to_numeric(
                filtered["current_odds"],
                errors="coerce",
            )
            filtered = filtered[
                (odds >= low)
                & (odds <= high)
            ]
            continue

        caff_count = pd.to_numeric(
            filtered["c_aff_count"],
            errors="coerce",
        )

        if condition == "C.AFF. comparazioni ≤200":
            filtered = filtered[caff_count <= 200]
            continue

        if condition == "C.AFF. comparazioni 201-500":
            filtered = filtered[
                (caff_count >= 201)
                & (caff_count <= 500)
            ]
            continue

        if condition == "C.AFF. comparazioni ≥501":
            filtered = filtered[caff_count >= 501]
            continue

        movement = pd.to_numeric(
            filtered["_odds_move_pct"],
            errors="coerce",
        )

        if condition == "Quota scesa >=5%":
            filtered = filtered[movement <= -5.0]
            continue

        if condition == "Quota scesa 2-5%":
            filtered = filtered[
                (movement >= -5.0)
                & (movement <= -2.0)
            ]
            continue

        if condition == "Quota salita 2-5%":
            filtered = filtered[
                (movement >= 2.0)
                & (movement <= 5.0)
            ]
            continue

        if condition == "Quota salita >=5%":
            filtered = filtered[movement >= 5.0]
            continue

        value = pd.to_numeric(
            filtered["_value_vs_fair_pct"],
            errors="coerce",
        )

        if condition == "Value >=2%":
            filtered = filtered[value >= 2.0]
            continue

        if condition == "Value >=5%":
            filtered = filtered[value >= 5.0]
            continue

        if condition == "Value >=10%":
            filtered = filtered[value >= 10.0]
            continue

        if condition == "Value negativo":
            filtered = filtered[
                filtered["_value_negative"].fillna(False).astype(bool)
            ]
            continue

        allb_delta = pd.to_numeric(
            filtered["_allb_delta"],
            errors="coerce",
        )

        if condition == "Allibramento > media":
            filtered = filtered[allb_delta > 0]
            continue

        if condition == "Allibramento < media":
            filtered = filtered[allb_delta < 0]
            continue

    return filtered.copy()


def max_losing_streak(df):
    if df.empty or "outcome" not in df.columns:
        return 0
    streak = 0
    worst = 0
    ordered = df.sort_values(["date", "time", "id"])
    for value in ordered["outcome"].astype(str):
        if value == "P":
            streak += 1
            worst = max(worst, streak)
        else:
            streak = 0
    return worst


def max_matches_per_day(df):
    """Massimo numero di partite della selezione presenti nella stessa data."""
    if df is None or df.empty or "date" not in df.columns:
        return 0

    dates = pd.to_datetime(df["date"], errors="coerce").dt.normalize()
    daily_counts = dates.dropna().value_counts()
    return int(daily_counts.max()) if not daily_counts.empty else 0


def strategy_statistics(df):
    s = summary(df)
    return {
        **s,
        "max_losing_streak": max_losing_streak(df),
        "max_matches_per_day": max_matches_per_day(df),
    }


STRATEGY_ODDS_RANGES = [
    (1.20, 1.39), (1.40, 1.49), (1.50, 1.59), (1.60, 1.69),
    (1.70, 1.79), (1.80, 1.99), (2.00, 2.24), (2.25, 2.49),
    (2.50, 2.99), (3.00, 99.00),

    # Range più ampi e sovrapposti
    (1.20, 1.50), (1.20, 1.70), (1.20, 2.00),
    (1.30, 1.60), (1.30, 1.80), (1.30, 2.00),
    (1.40, 1.60), (1.40, 1.80), (1.40, 2.00),
    (1.50, 1.80), (1.50, 2.00), (1.50, 2.20),
    (1.60, 2.00), (1.60, 2.20), (1.70, 2.20),
    (1.80, 2.50), (1.20, 1.45),
]


# Una griglia più fitta per le quote basse. Gli estremi sono in centesimi.
ODDS_SEARCH_POINTS = (
    *range(110, 200, 5),
    *range(200, 300, 10),
    *range(300, 501, 25),
)
AUTOMATIC_ODDS_RANGES = tuple(dict.fromkeys([
    *STRATEGY_ODDS_RANGES,
    *((low / 100, high / 100) for low, high in combinations(ODDS_SEARCH_POINTS, 2)
      if high - low >= 10),
]))


def strategy_odds_group(strategy):
    band = re.search(r"(?:^| \+ )Quota (\d+\.\d{2})-(\d+\.\d{2})(?:$| \+ )", strategy)
    if band is None:
        return "senza fascia"
    low, high = (int(value.replace(".", "")) for value in band.groups())
    width = high - low
    if width <= 15:
        return "breve"
    return "intermedia" if width < 30 else "ampia"


def odds_range_analysis(df):
    rows = []
    odds = pd.to_numeric(df["current_odds"], errors="coerce")

    for low, high in STRATEGY_ODDS_RANGES:
        subset = df[(odds >= low) & (odds <= high)].copy()
        if subset.empty:
            continue

        s = strategy_statistics(subset)
        label = f"{low:.2f}+" if high >= 99 else f"{low:.2f}–{high:.2f}"

        rows.append({
            "Range quota": label,
            "Partite": s["closed"],
            "Vinte": s["wins"],
            "Perse": s["losses"],
            "Win rate %": round(s["win_rate"], 2),
            "Quota media": round(s["avg_odds"], 2),
            "Puntato €": round(s["staked"], 2),
            "Profitto €": round(s["profit"], 2),
            "ROI %": round(s["roi"], 2),
            "Utile medio / giocata €": round(s["avg_profit_per_bet"], 2),
            "Rendimento medio su puntata %": round(s["avg_profit_per_bet_pct"], 2),
            "Profitto / 100€": round(
                (s["profit"] / s["staked"] * 100) if s["staked"] else 0,
                2,
            ),
            "Max perdite consecutive": s["max_losing_streak"],
        })

    if not rows:
        return pd.DataFrame()

    return pd.DataFrame(rows).sort_values(
        ["Profitto €", "ROI %", "Partite"],
        ascending=[False, False, False],
    ).reset_index(drop=True)


def add_strategy_derived_columns(df):
    out = df.copy()
    current = pd.to_numeric(out["current_odds"], errors="coerce")
    opening = pd.to_numeric(out["opening_odds"], errors="coerce")
    fair = pd.to_numeric(out["fair_odds"], errors="coerce")
    allb_value = pd.to_numeric(out["allibramento_value"], errors="coerce")
    allb_avg = pd.to_numeric(out["allibramento_avg"], errors="coerce")

    out["_odds_move_pct"] = ((current / opening) - 1.0) * 100.0
    out.loc[(opening <= 0) | opening.isna() | current.isna(), "_odds_move_pct"] = pd.NA

    out["_value_vs_fair_pct"] = ((current / fair) - 1.0) * 100.0
    out.loc[(fair <= 0) | fair.isna() | current.isna(), "_value_vs_fair_pct"] = pd.NA

    out["_allb_delta"] = allb_value - allb_avg
    out.loc[
        allb_value.isna()
        | allb_avg.isna()
        | (allb_value <= 0)
        | (allb_avg <= 0),
        "_allb_delta",
    ] = pd.NA

    # Definizione unica e completa di "Value negativo".
    # 1) Se la quota reale è disponibile, usa quota attuale < quota reale.
    # 2) Se fair_odds manca/vale 0 (caso frequente nel database storico),
    #    usa il segnale equivalente disponibile al momento della raccolta:
    #    allibramento_value < allibramento_avg.
    # In questo modo le righe non vengono eliminate solo perché fair_odds=0
    # e motore, dettagli e Partite da giocare usano lo stesso universo.
    fair_available = fair.notna() & (fair > 0) & current.notna()
    value_negative = pd.Series(False, index=out.index, dtype=bool)
    value_negative.loc[fair_available] = (
        out.loc[fair_available, "_value_vs_fair_pct"] < 0
    ).fillna(False)
    fallback_available = (
        ~fair_available
        & out["_allb_delta"].notna()
    )
    value_negative.loc[fallback_available] = (
        out.loc[fallback_available, "_allb_delta"] < 0
    ).fillna(False)

    out["_value_negative"] = value_negative
    out["_value_negative_source"] = np.select(
        [fair_available, fallback_available],
        ["quota reale", "allibramento"],
        default="non disponibile",
    )
    return out



def official_operational_status(df):
    """
    Stato operativo della strategia ufficiale.
    Non cambia la strategia ufficiale: misura solo la salute recente.
    """
    closed = df[df["outcome"].isin(["V", "P"])].copy()
    if closed.empty:
        return {
            "status": "⚪ DATI INSUFFICIENTI",
            "roi20": 0.0,
            "roi50": 0.0,
            "drawdown_eur": 0.0,
            "drawdown_pct": 0.0,
        }

    closed = closed.sort_values(["date", "time", "id"]).copy()

    last20 = closed.tail(20)
    last50 = closed.tail(50)
    roi20 = float(summary(last20)["roi"]) if not last20.empty else 0.0
    roi50 = float(summary(last50)["roi"]) if not last50.empty else 0.0

    profits = pd.to_numeric(closed["profit"], errors="coerce").fillna(0.0)
    cumulative = profits.cumsum()
    peak = float(cumulative.cummax().max()) if not cumulative.empty else 0.0
    current = float(cumulative.iloc[-1]) if not cumulative.empty else 0.0
    drawdown_eur = max(0.0, peak - current)
    drawdown_pct = (drawdown_eur / peak * 100.0) if peak > 0 else 0.0

    # ROSSO solo con deterioramento contemporaneo su breve, medio periodo
    # e drawdown molto importante: evita stop per poche sconfitte casuali.
    if (
        len(closed) >= 50
        and roi20 <= -10.0
        and roi50 <= -5.0
        and drawdown_pct >= 50.0
    ):
        status = "🔴 SOSPENDI"
    elif (
        roi20 < 0.0
        or roi50 < 0.0
        or drawdown_pct >= 35.0
    ):
        status = "🟡 SEGUI CON CAUTELA"
    else:
        status = "🟢 SEGUI"

    return {
        "status": status,
        "roi20": roi20,
        "roi50": roi50,
        "drawdown_eur": drawdown_eur,
        "drawdown_pct": drawdown_pct,
    }

def stability_statistics(df):
    if df.empty:
        return {"positive_blocks":0,"total_blocks":0,"stability_pct":0.0,"worst_block_roi":0.0}

    ordered = df.sort_values(["date", "time", "id"]).copy()
    n = len(ordered)
    if n < 6:
        return {"positive_blocks":0,"total_blocks":0,"stability_pct":0.0,"worst_block_roi":0.0}

    cuts = [0, n // 3, (2 * n) // 3, n]
    rois = []
    for i in range(3):
        block = ordered.iloc[cuts[i]:cuts[i+1]]
        if not block.empty:
            rois.append(summary(block)["roi"])

    if not rois:
        return {"positive_blocks":0,"total_blocks":0,"stability_pct":0.0,"worst_block_roi":0.0}

    positive = sum(1 for roi in rois if roi > 0)
    return {
        "positive_blocks": positive,
        "total_blocks": len(rois),
        "stability_pct": positive / len(rois) * 100.0,
        "worst_block_roi": min(rois),
    }


@st.cache_data(show_spinner=False)
def automatic_strategy_search(
    df,
    min_sample=10,
    max_filters=3,
    top_n=100,
    validation_ratio=0.30,
):
    closed = df[df["outcome"].isin(["V", "P"])].copy()
    if closed.empty:
        return pd.DataFrame(), {}

    closed = add_strategy_derived_columns(closed)
    closed = closed.sort_values(["date", "time", "id"]).copy()
    closed = closed.reset_index(drop=False).rename(columns={"index": "_source_index"})

    baseline_stats = strategy_statistics(closed)
    baseline_roi = baseline_stats["roi"]
    dimensions = {}
    n_rows = len(closed)

    categorical = {
        "ALLB colore": "allibramento_color",
        "ALLB indicatore": "allb",
        "MTR": "mtr",
        "SCL": "scl",
        "CAL": "cal",
        "STATUS": "status",
        "C.AFF.": "c_aff",
        "FLBK": "flbk",
        "C.FB.": "c_fb",
        "QRA/QA": "qra_qa",
        "QI/QA": "qi_qa",
        "Campionato": "league",
    }

    numeric_cache = {}

    for label, column in categorical.items():
        if column not in closed.columns:
            continue

        arr = (
            closed[column]
            .fillna("")
            .astype(str)
            .str.strip()
            .to_numpy()
        )

        for value in pd.unique(arr):
            if value and value.lower() not in {"nan", "none"}:
                mask = arr == value
                if mask.any():
                    dimensions[f"{label}={value}"] = {
                        "family": column,
                        "mask": mask,
                    }

    def num_array(column):
        if column not in numeric_cache:
            numeric_cache[column] = pd.to_numeric(
                closed[column], errors="coerce"
            ).to_numpy()
        return numeric_cache[column]

    # Numero Comparazioni Affini
    caff_count = num_array("c_aff_count")

    mask = (~np.isnan(caff_count)) & (caff_count <= 200)
    if mask.any():
        dimensions["C.AFF. comparazioni ≤200"] = {
            "family": "c_aff_count",
            "mask": mask,
        }

    mask = (
        (~np.isnan(caff_count))
        & (caff_count >= 201)
        & (caff_count <= 500)
    )
    if mask.any():
        dimensions["C.AFF. comparazioni 201-500"] = {
            "family": "c_aff_count",
            "mask": mask,
        }

    mask = (~np.isnan(caff_count)) & (caff_count >= 501)
    if mask.any():
        dimensions["C.AFF. comparazioni ≥501"] = {
            "family": "c_aff_count",
            "mask": mask,
        }

    odds = num_array("current_odds")
    for low, high in AUTOMATIC_ODDS_RANGES:
        mask = (odds >= low) & (odds <= high)
        if mask.any():
            dimensions[f"Quota {low:.2f}-{high:.2f}"] = {
                "family": "current_odds",
                "mask": mask,
            }

    move = num_array("_odds_move_pct")
    movement_filters = [
        ("Quota scesa >=5%", None, -5.0),
        ("Quota scesa 2-5%", -5.0, -2.0),
        ("Quota salita 2-5%", 2.0, 5.0),
        ("Quota salita >=5%", 5.0, None),
    ]

    for label, low, high in movement_filters:
        mask = np.ones(n_rows, dtype=bool)
        mask &= ~np.isnan(move)
        if low is not None:
            mask &= move >= low
        if high is not None:
            mask &= move <= high

        if mask.any():
            dimensions[label] = {
                "family": "_odds_move_pct",
                "mask": mask,
            }

    value_series = num_array("_value_vs_fair_pct")
    for label, threshold in [
        ("Value >=2%", 2.0),
        ("Value >=5%", 5.0),
        ("Value >=10%", 10.0),
    ]:
        mask = (~np.isnan(value_series)) & (value_series >= threshold)
        if mask.any():
            dimensions[label] = {
                "family": "_value_vs_fair_pct",
                "mask": mask,
            }

    value_negative = (
        closed["_value_negative"]
        .fillna(False)
        .astype(bool)
        .to_numpy()
    )
    if value_negative.any():
        dimensions["Value negativo"] = {
            "family": "_value_negative",
            "mask": value_negative,
        }

    items = [
        (label, spec) for label, spec in dimensions.items()
        if np.count_nonzero(spec["mask"]) >= min_sample
    ]

    def candidates(size, start=0, labels=(), families=frozenset(), mask=None):
        if size == 0:
            yield labels, mask
            return
        for index in range(start, len(items)):
            label, spec = items[index]
            family = spec["family"]
            if family in families:
                continue
            selection = spec["mask"] if mask is None else mask & spec["mask"]
            if np.count_nonzero(selection) >= min_sample:
                yield from candidates(
                    size - 1, index + 1, (*labels, label),
                    families | {family}, selection,
                )

    def roi(profit, stake):
        return float(profit / stake * 100.0) if stake else 0.0

    def ranking_key(row):
        return row["Punteggio"], row["Profitto €"], row["ROI %"], row["Partite"]

    required_matches = elite_required_matches(n_rows)
    per_group = max(1, math.ceil(top_n / 4))
    preset_bands = {f"Quota {low:.2f}-{high:.2f}" for low, high in STRATEGY_ODDS_RANGES}
    shortlist_limit = top_n + 4 * per_group + len(preset_bands)

    def balanced_shortlist(rows):
        ordered = sorted(rows, key=ranking_key, reverse=True)
        finalist_ids = {row["ID"] for row in ordered[:top_n]}
        ready_first = sorted(
            ordered,
            key=lambda row: (
                row["Partite"] >= required_matches
                and row["Validata"] == "✅"
                and row["Stabilità %"] >= 66.7
            ),
            reverse=True,
        )
        group_counts = {}
        kept_presets = set()
        for row in ready_first:
            name = row["Strategia"]
            group = strategy_odds_group(name)
            if group_counts.get(group, 0) < per_group:
                finalist_ids.add(row["ID"])
                group_counts[group] = group_counts.get(group, 0) + 1
            for condition in name.split(" + "):
                if condition in preset_bands and condition not in kept_presets:
                    finalist_ids.add(row["ID"])
                    kept_presets.add(condition)
        return [row for row in ordered if row["ID"] in finalist_ids]

    stakes = pd.to_numeric(closed["stake"], errors="coerce").fillna(0).to_numpy()
    profits = pd.to_numeric(closed["profit"], errors="coerce").fillna(0).to_numpy()
    winners = closed["outcome"].eq("V").to_numpy()
    played_odds = pd.to_numeric(closed["played_odds"], errors="coerce").to_numpy()
    date_codes, _ = pd.factorize(pd.to_datetime(closed["date"], errors="coerce").dt.normalize())
    source_indices = closed["_source_index"].to_numpy()
    results = []
    selections = {}
    seen_selections = set()
    all_candidates = (
        candidate for size in range(1, max_filters + 1)
        for candidate in candidates(size)
    )
    for candidate_number, (labels, mask) in enumerate(all_candidates, start=1):
        # I candidati con meno filtri vengono visitati per primi.
        signature = np.packbits(mask).tobytes()
        if signature in seen_selections:
            continue
        seen_selections.add(signature)

        positions = np.flatnonzero(mask)
        n = len(positions)
        stake = stakes[positions]
        profit = profits[positions]
        staked = float(stake.sum())
        total_profit = float(profit.sum())
        total_roi = roi(total_profit, staked)
        win_positions = np.flatnonzero(winners[positions])
        wins = len(win_positions)
        win_rate = wins / n * 100.0
        win_boundaries = np.concatenate(([-1], win_positions, [n]))
        max_losing_streak = int(np.diff(win_boundaries).max() - 1)

        validation_n = max(1, int(math.ceil(n * validation_ratio)))
        train_n = n - validation_n
        use_validation = train_n >= 2 and validation_n >= 2

        if use_validation:
            train_roi = roi(profit[:train_n].sum(), stake[:train_n].sum())
            test_roi = roi(profit[train_n:].sum(), stake[train_n:].sum())
        else:
            train_roi = total_roi
            test_roi = 0.0

        block_rois = []
        if n >= 6:
            boundaries = (0, n // 3, 2 * n // 3, n)
            block_rois = [
                roi(profit[left:right].sum(), stake[left:right].sum())
                for left, right in zip(boundaries, boundaries[1:])
            ]
        positive_blocks = sum(value > 0 for value in block_rois)
        stability_pct = positive_blocks / len(block_rois) * 100.0 if block_rois else 0.0
        sample_reliability = min(1.0, n / 100.0)

        if use_validation:
            if train_roi > 0 and test_roi > 0:
                validation_factor = 1.0
            elif train_roi > 0 and test_roi >= 0:
                validation_factor = 0.80
            elif test_roi < 0:
                validation_factor = 0.35
            else:
                validation_factor = 0.55
        else:
            validation_factor = 0.50

        streak_penalty = 1 / (
            1 + 0.12 * max_losing_streak
        )

        stability_factor = (
            0.55 + 0.45 * (stability_pct / 100.0)
            if block_rois
            else 0.60
        )

        roi_delta_vs_base = total_roi - baseline_roi

        score = (
            total_roi * 0.35
            + win_rate * 0.10
            + (total_profit / 20.0) * 0.30
            + roi_delta_vs_base * 0.25
        )
        score *= (
            sample_reliability
            * validation_factor
            * streak_penalty
            * stability_factor
        )

        if n < 30:
            trust_label = "🔴 Esplorativa"
        elif n < 50:
            trust_label = "🟠 Primi segnali"
        elif n < 100:
            trust_label = "🟡 Interessante"
        elif n < 200:
            trust_label = "🟢 Abbastanza solida"
        else:
            trust_label = "🟢🟢 Molto più solida"

        strategy_id = f"S{candidate_number:05d}"
        dates = date_codes[positions]
        max_daily = int(np.unique(dates[dates >= 0], return_counts=True)[1].max(initial=0))
        candidate_odds = played_odds[positions]
        valid_odds = candidate_odds[~np.isnan(candidate_odds)]
        average_odds = float(valid_odds.mean()) if valid_odds.size else np.nan

        results.append({
            "ID": strategy_id,
            "Strategia": " + ".join(labels),
            "Partite": n,
            "Max partite in un giorno": max_daily,
            "Attendibilità": trust_label,
            "Vinte": wins,
            "Perse": n - wins,
            "Win rate %": round(win_rate, 2),
            "Quota media": round(average_odds, 2),
            "Puntato €": round(staked, 2),
            "Profitto €": round(total_profit, 2),
            "ROI %": round(total_roi, 2),
            "Utile medio / giocata €": round(total_profit / n, 2),
            "Rendimento medio su puntata %": round(
                total_roi, 2
            ),
            "ROI base %": round(baseline_roi, 2),
            "Δ ROI vs base": round(roi_delta_vs_base, 2),
            "Profitto / 100€": round(
                (total_profit / staked * 100)
                if staked else 0,
                2,
            ),
            "Max perdite consecutive": max_losing_streak,
            "Blocchi positivi": (
                f"{positive_blocks}/{len(block_rois)}"
                if block_rois else "n.d."
            ),
            "Stabilità %": round(stability_pct, 1),
            "Peggior ROI blocco %": (
                round(min(block_rois), 2)
                if block_rois else None
            ),
            "ROI ricerca %": round(train_roi, 2),
            "ROI verifica %": (
                round(test_roi, 2) if use_validation else None
            ),
            "Partite verifica": (
                validation_n if use_validation else 0
            ),
            "Validata": (
                "✅"
                if use_validation
                and train_roi > 0
                and test_roi > 0
                else "⚠️"
            ),
            "Affidabilità campione %": round(sample_reliability * 100, 1),
            "Punteggio": round(score, 2),
        })

        selections[strategy_id] = source_indices[positions].tolist()
        if len(results) >= shortlist_limit + 512:
            results = balanced_shortlist(results)
            selections = {row["ID"]: selections[row["ID"]] for row in results}

    if not results:
        return pd.DataFrame(), {}

    table = pd.DataFrame(balanced_shortlist(results))

    valid_ids = set(table["ID"])
    selections = {
        sid: idx
        for sid, idx in selections.items()
        if sid in valid_ids
    }

    return table, selections




@st.cache_resource
def strategy_background_state():
    """Stato condiviso tra le sessioni Streamlit per la ricerca strategie."""
    return {
        "lock": threading.RLock(),
        "running": False,
        "ranking": None,
        "selections": {},
        "signature": "",
        "error": "",
        "started_at": "",
        "finished_at": "",
        "thread": None,
    }


def _strategy_background_worker(
    closed,
    min_sample,
    max_filters,
    top_n,
    validation_ratio,
    signature,
):
    state = strategy_background_state()
    try:
        ranking, selections = automatic_strategy_search(
            closed,
            min_sample=int(min_sample),
            max_filters=int(max_filters),
            top_n=int(top_n),
            validation_ratio=float(validation_ratio),
        )
        with state["lock"]:
            state["ranking"] = ranking
            state["selections"] = selections
            state["signature"] = signature
            state["error"] = ""
            state["finished_at"] = datetime.now(timezone.utc).isoformat()
            state["running"] = False
    except Exception as exc:
        with state["lock"]:
            state["error"] = str(exc)
            state["finished_at"] = datetime.now(timezone.utc).isoformat()
            state["running"] = False


def start_strategy_background_search(
    closed,
    min_sample,
    max_filters,
    top_n,
    validation_ratio,
    signature,
):
    state = strategy_background_state()
    with state["lock"]:
        if state["running"]:
            return False
        state["running"] = True
        state["error"] = ""
        state["started_at"] = datetime.now(timezone.utc).isoformat()
        worker = threading.Thread(
            target=_strategy_background_worker,
            kwargs={
                "closed": closed.copy(deep=True),
                "min_sample": int(min_sample),
                "max_filters": int(max_filters),
                "top_n": int(top_n),
                "validation_ratio": float(validation_ratio),
                "signature": signature,
            },
            daemon=True,
            name="stats4bets-strategy-search",
        )
        state["thread"] = worker
        worker.start()
    return True




def load_scheduled_strategy_result():
    """Carica l'ultima ricerca automatica salvata dal processo pianificato."""
    path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "strategy_latest.json",
    )
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        ranking_rows = payload.get("ranking") or []
        ranking = pd.DataFrame(ranking_rows)
        selections = {
            str(key): [int(value) for value in (values or [])]
            for key, values in (payload.get("selections") or {}).items()
        }
        return {
            "ranking": ranking,
            "selections": selections,
            "engine_signature": str(
                payload.get("engine_signature") or ""
            ),
            "generated_at": str(payload.get("generated_at") or ""),
        }
    except Exception:
        return None


STRATEGY_HISTORY_TABLE = "strategy_history"


def strategy_ranking_signature(ranking):
    if ranking is None or ranking.empty:
        return ""

    cols = ["Strategia", "Partite", "ROI %", "Profitto €", "Punteggio"]
    available = [c for c in cols if c in ranking.columns]
    compact = ranking[available].fillna("").astype(str)

    raw = "\n".join(
        "|".join(row)
        for row in compact.to_numpy().tolist()
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def save_strategy_snapshot(ranking):
    if not use_supabase():
        return {
            "ok": False,
            "saved": False,
            "message": "Storico disponibile solo con Supabase.",
        }

    if ranking is None or ranking.empty:
        return {
            "ok": True,
            "saved": False,
            "message": "Classifica vuota: nessuno snapshot salvato.",
        }

    client = supabase_client()
    signature = strategy_ranking_signature(ranking)

    try:
        # Leggiamo più righe perché nella stessa tabella vengono salvati
        # anche gli stati tecnici __SYSTEM_STATE__. Quelli NON devono
        # essere considerati come ultimo snapshot della classifica.
        previous_rows = (
            client.table(STRATEGY_HISTORY_TABLE)
            .select("signature,strategy,captured_at")
            .order("captured_at", desc=True)
            .limit(500)
            .execute()
            .data
            or []
        )
    except Exception as exc:
        return {
            "ok": False,
            "saved": False,
            "message": f"Tabella storico non disponibile. Dettaglio: {exc}",
        }

    previous_signature = ""
    for previous_row in previous_rows:
        strategy_value = str(previous_row.get("strategy") or "")
        if strategy_value.startswith(SYSTEM_STATE_PREFIX):
            continue
        previous_signature = str(previous_row.get("signature") or "")
        break

    if previous_signature == signature:
        return {
            "ok": True,
            "saved": False,
            "message": "Classifica invariata: snapshot non duplicato.",
        }

    captured_at = datetime.now(timezone.utc).isoformat()
    snapshot_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")

    rows = []
    for position, (_, row) in enumerate(ranking.iterrows(), start=1):
        rows.append({
            "snapshot_id": snapshot_id,
            "captured_at": captured_at,
            "signature": signature,
            "rank_position": position,
            "strategy": str(row.get("Strategia", "")),
            "matches_count": int(row.get("Partite", 0) or 0),
            "roi": float(row.get("ROI %", 0) or 0),
            "profit": float(row.get("Profitto €", 0) or 0),
            "score": float(row.get("Punteggio", 0) or 0),
        })

    try:
        client.table(STRATEGY_HISTORY_TABLE).insert(rows).execute()
    except Exception as exc:
        return {
            "ok": False,
            "saved": False,
            "message": f"Errore salvataggio storico: {exc}",
        }

    return {
        "ok": True,
        "saved": True,
        "message": f"Nuovo snapshot salvato: {len(rows)} strategie.",
    }



def ensure_current_strategy_snapshot(ranking):
    """
    Garantisce che la classifica che l'utente sta vedendo adesso
    sia anche l'ultimo vero snapshot nello storico.

    È intenzionalmente idempotente: se la classifica non è cambiata,
    save_strategy_snapshot non crea duplicati.
    """
    if ranking is None or ranking.empty:
        return {
            "ok": True,
            "saved": False,
            "message": "Classifica vuota.",
        }

    return save_strategy_snapshot(ranking)




def fetch_all_strategy_history_rows(page_size=1000):
    """
    Legge TUTTO lo storico strategy_history da Supabase con paginazione.

    Supabase/PostgREST può limitare una singola select a circa 1000 righe.
    Senza paginazione, con 50 strategie per snapshot, dopo circa 20 snapshot
    l'app smette di vedere i nuovi dati. Questa funzione evita il problema
    senza cancellare o modificare lo storico esistente.
    """
    if not use_supabase():
        return []

    client = supabase_client()
    all_rows = []
    offset = 0

    while True:
        try:
            response = (
                client.table(STRATEGY_HISTORY_TABLE)
                .select(
                    "snapshot_id,captured_at,rank_position,"
                    "strategy,matches_count,roi,profit,score,signature"
                )
                .order("captured_at")
                .range(offset, offset + page_size - 1)
                .execute()
            )
            batch = response.data or []
        except Exception:
            return all_rows

        all_rows.extend(batch)

        if len(batch) < page_size:
            break

        offset += page_size

        # Protezione solo contro loop anomali.
        if offset > 200000:
            break

    return all_rows



def strategy_history_summary(current_strategies=None, current_ranking=None):
    """
    Riassunto storico robusto.

    Legge tutto lo storico Supabase e, se la classifica corrente non è ancora
    rappresentata dall'ultimo snapshot persistito, aggiunge in memoria uno
    SNAPSHOT VIRTUALE corrente.

    Questo NON cancella e NON modifica lo storico esistente.
    Serve solo a garantire che:
    - Ultima posizione = posizione realmente visibile adesso;
    - Top 5 % e Top 10 % includano la rilevazione corrente;
    - la Classifica Elite non lavori su uno storico rimasto indietro.
    """
    if not use_supabase():
        return pd.DataFrame(), 0

    rows = fetch_all_strategy_history_rows()
    if rows is None:
        rows = []

    # Escludiamo gli stati tecnici.
    real_rows = [
        r for r in rows
        if not str(r.get("strategy") or "").startswith(SYSTEM_STATE_PREFIX)
    ]

    hist = pd.DataFrame(real_rows)

    if hist.empty:
        hist = pd.DataFrame(columns=[
            "snapshot_id","captured_at","rank_position","strategy",
            "matches_count","roi","profit","score","signature"
        ])

    # -----------------------------------------------------------
    # SNAPSHOT CORRENTE VIRTUALE
    # -----------------------------------------------------------
    virtual_added = False

    if (
        current_ranking is not None
        and isinstance(current_ranking, pd.DataFrame)
        and not current_ranking.empty
    ):
        current_signature = strategy_ranking_signature(current_ranking)

        saved_signatures = set()
        if "signature" in hist.columns and not hist.empty:
            saved_signatures = set(
                hist["signature"]
                .fillna("")
                .astype(str)
                .tolist()
            )

        # Se la classifica corrente non è già realmente salvata,
        # la aggiungiamo SOLO in memoria per i calcoli.
        if current_signature and current_signature not in saved_signatures:
            now = pd.Timestamp.now(tz="UTC")
            virtual_snapshot_id = "__CURRENT_VIRTUAL__"

            virtual_rows = []
            for position, (_, row) in enumerate(
                current_ranking.iterrows(),
                start=1,
            ):
                virtual_rows.append({
                    "snapshot_id": virtual_snapshot_id,
                    "captured_at": now,
                    "rank_position": position,
                    "strategy": str(row.get("Strategia", "")),
                    "matches_count": int(row.get("Partite", 0) or 0),
                    "roi": float(row.get("ROI %", 0) or 0),
                    "profit": float(row.get("Profitto €", 0) or 0),
                    "score": float(row.get("Punteggio", 0) or 0),
                    "signature": current_signature,
                })

            if virtual_rows:
                hist = pd.concat(
                    [hist, pd.DataFrame(virtual_rows)],
                    ignore_index=True,
                )
                virtual_added = True

    if hist.empty:
        return pd.DataFrame(), 0

    hist["captured_at"] = pd.to_datetime(
        hist["captured_at"],
        errors="coerce",
        utc=True,
    )

    for col in [
        "rank_position",
        "matches_count",
        "roi",
        "profit",
        "score",
    ]:
        if col in hist.columns:
            hist[col] = pd.to_numeric(
                hist[col],
                errors="coerce",
            )

    snapshot_meta = (
        hist[["snapshot_id", "captured_at"]]
        .drop_duplicates("snapshot_id")
        .sort_values("captured_at")
        .reset_index(drop=True)
    )

    total_snapshots = len(snapshot_meta)

    if current_strategies:
        wanted = set(str(x) for x in current_strategies)
        strategies = [
            s
            for s in hist["strategy"].dropna().astype(str).unique()
            if s in wanted
        ]
    else:
        strategies = list(
            hist["strategy"].dropna().astype(str).unique()
        )

    output = []

    for strategy in strategies:
        sdf = hist[
            hist["strategy"].astype(str) == strategy
        ].copy()

        if sdf.empty:
            continue

        first_seen = sdf["captured_at"].min()

        eligible = snapshot_meta[
            snapshot_meta["captured_at"] >= first_seen
        ]

        denominator = max(1, len(eligible))

        appearances = int(
            sdf["snapshot_id"].nunique()
        )

        top5 = int(
            sdf.loc[
                sdf["rank_position"] <= 5,
                "snapshot_id",
            ].nunique()
        )

        top10 = int(
            sdf.loc[
                sdf["rank_position"] <= 10,
                "snapshot_id",
            ].nunique()
        )

        latest = (
            sdf.sort_values(
                ["captured_at", "snapshot_id"]
            )
            .iloc[-1]
        )

        output.append({
            "Strategia": strategy,
            "Rilevazioni": appearances,
            "Top 5 %": round(
                top5 / denominator * 100,
                1,
            ),
            "Top 10 %": round(
                top10 / denominator * 100,
                1,
            ),
            "Posizione media": round(
                float(sdf["rank_position"].mean()),
                2,
            ),
            "Ultima posizione": int(
                latest["rank_position"]
            ),
            "Ultimo campione": int(
                latest["matches_count"]
                if pd.notna(latest["matches_count"])
                else 0
            ),
            "Ultimo ROI %": round(
                float(latest["roi"])
                if pd.notna(latest["roi"])
                else 0.0,
                2,
            ),
            "Ultimo punteggio": round(
                float(latest["score"])
                if pd.notna(latest["score"])
                else 0.0,
                2,
            ),
            "_virtual_current": virtual_added,
        })

    if not output:
        return pd.DataFrame(), total_snapshots

    result = pd.DataFrame(output).sort_values(
        [
            "Top 5 %",
            "Top 10 %",
            "Posizione media",
            "Rilevazioni",
        ],
        ascending=[
            False,
            False,
            True,
            False,
        ],
    ).reset_index(drop=True)

    return result, total_snapshots



def definitive_strategy_ranking(ranking, history_table, snapshot_count, selections=None):
    """
    Classifica definitiva con rimozione automatica delle strategie equivalenti.

    Due strategie sono considerate duplicate quando selezionano ESATTAMENTE
    le stesse partite. In quel caso viene tenuta una sola riga:
    - prima si preferisce la strategia con meno filtri, quindi più semplice;
    - a parità di complessità si tiene quella con punteggio definitivo migliore.
    """
    if ranking is None or ranking.empty:
        return pd.DataFrame()

    selections = selections or {}
    current = ranking.copy()

    def norm(series, higher_is_better=True):
        s = pd.to_numeric(series, errors="coerce")
        if s.notna().sum() == 0:
            return pd.Series(50.0, index=series.index)

        lo = float(s.min())
        hi = float(s.max())

        if math.isclose(lo, hi):
            out = pd.Series(50.0, index=series.index)
        else:
            out = (s - lo) / (hi - lo) * 100.0

        if not higher_is_better:
            out = 100.0 - out

        return out.fillna(0.0)

    current["_score_now"] = norm(current["Punteggio"])
    current["_sample"] = pd.to_numeric(
        current["Affidabilità campione %"],
        errors="coerce",
    ).fillna(0).clip(0, 100)

    current["_stability_now"] = pd.to_numeric(
        current["Stabilità %"],
        errors="coerce",
    ).fillna(0).clip(0, 100)

    current["_validation"] = current["Validata"].astype(str).map(
        lambda x: 100.0 if "✅" in x else 35.0
    )

    if history_table is None or history_table.empty:
        current["Rilevazioni"] = 0
        current["Top 5 %"] = 0.0
        current["Top 10 %"] = 0.0
        current["Posizione media"] = np.nan
        current["_history"] = 0.0
    else:
        hist = history_table[
            [
                "Strategia",
                "Rilevazioni",
                "Top 5 %",
                "Top 10 %",
                "Posizione media",
            ]
        ].copy()

        current = current.merge(
            hist,
            on="Strategia",
            how="left",
        )

        current["Rilevazioni"] = pd.to_numeric(
            current["Rilevazioni"],
            errors="coerce",
        ).fillna(0).astype(int)

        current["Top 5 %"] = pd.to_numeric(
            current["Top 5 %"],
            errors="coerce",
        ).fillna(0.0)

        current["Top 10 %"] = pd.to_numeric(
            current["Top 10 %"],
            errors="coerce",
        ).fillna(0.0)

        pos_component = norm(
            current["Posizione media"],
            higher_is_better=False,
        )

        obs_component = (
            current["Rilevazioni"].clip(upper=10)
            / 10.0
            * 100.0
        )

        current["_history"] = (
            current["Top 5 %"] * 0.40
            + current["Top 10 %"] * 0.20
            + pos_component * 0.20
            + obs_component * 0.20
        )

    maturity = min(
        1.0,
        max(0, snapshot_count) / 10.0,
    )
    history_weight = 0.35 * maturity
    current_weight = 1.0 - history_weight

    current["_current_quality"] = (
        current["_score_now"] * 0.45
        + current["_sample"] * 0.20
        + current["_stability_now"] * 0.20
        + current["_validation"] * 0.15
    )

    current["Punteggio definitivo"] = (
        current["_current_quality"] * current_weight
        + current["_history"] * history_weight
    ).round(2)

    def state(row):
        obs = int(row.get("Rilevazioni", 0) or 0)
        sample = int(row.get("Partite", 0) or 0)
        validated = "✅" in str(row.get("Validata", ""))

        if snapshot_count < 3 or obs < 3 or sample < 30:
            return "🔴 Provvisoria"

        if obs < 5 or sample < 50:
            return "🟠 In consolidamento"

        if obs < 10 or sample < 100 or not validated:
            return "🟡 Stabile"

        return "🟢 Molto stabile"

    current["Stato"] = current.apply(
        state,
        axis=1,
    )

    # ---------------------------------------------------------
    # RIMOZIONE STRATEGIE EQUIVALENTI
    # ---------------------------------------------------------
    # La firma è basata sugli indici reali delle partite selezionate.
    # Se due strategie hanno la stessa firma, stanno scegliendo
    # esattamente le stesse partite e quindi una delle due è ridondante.
    def selection_signature(strategy_id):
        selected = selections.get(
            str(strategy_id),
            selections.get(strategy_id, []),
        )

        if selected is None:
            selected = []

        normalized = sorted(
            {str(value) for value in selected}
        )

        if not normalized:
            # Se per qualche motivo non abbiamo gli indici,
            # NON uniamo la strategia ad altre.
            return f"UNIQUE::{strategy_id}"

        raw = "|".join(normalized)
        return hashlib.sha256(
            raw.encode("utf-8")
        ).hexdigest()

    current["_selection_signature"] = current["ID"].map(
        selection_signature
    )

    # Numero di filtri della strategia.
    # Esempio:
    # C.AFF.=VE -> 1
    # C.AFF.=VE + Quota 1.20-1.70 -> 2
    current["_filter_count"] = (
        current["Strategia"]
        .fillna("")
        .astype(str)
        .map(
            lambda value:
            0
            if not value.strip()
            else len(
                [
                    part
                    for part in value.split(" + ")
                    if part.strip()
                ]
            )
        )
    )

    current["_strategy_length"] = (
        current["Strategia"]
        .fillna("")
        .astype(str)
        .str.len()
    )

    group_sizes = (
        current.groupby(
            "_selection_signature"
        )["_selection_signature"]
        .transform("size")
    )

    current["Duplicati rimossi"] = (
        group_sizes - 1
    ).astype(int)

    # Dentro ogni gruppo equivalente teniamo prima la regola più semplice.
    # A parità di numero di filtri scegliamo quella col punteggio migliore.
    current = current.sort_values(
        [
            "_selection_signature",
            "_filter_count",
            "Punteggio definitivo",
            "Punteggio",
            "_strategy_length",
        ],
        ascending=[
            True,
            True,
            False,
            False,
            True,
        ],
    )

    current = current.drop_duplicates(
        subset=["_selection_signature"],
        keep="first",
    ).copy()

    # Solo dopo aver tolto i duplicati rifacciamo la classifica finale.
    current = current.sort_values(
        [
            "Punteggio definitivo",
            "Punteggio",
            "Partite",
        ],
        ascending=[
            False,
            False,
            False,
        ],
    ).reset_index(drop=True)

    current.insert(
        0,
        "Posizione",
        range(1, len(current) + 1),
    )

    keep = [
        "Posizione",
        "Strategia",
        "Stato",
        "Punteggio definitivo",
        "Partite",
        "Max partite in un giorno",
        "Vinte",
        "Perse",
        "Win rate %",
        "Quota media",
        "Profitto €",
        "ROI %",
        "Utile medio / giocata €",
        "Rendimento medio su puntata %",
        "Validata",
        "Stabilità %",
        "Rilevazioni",
        "Top 5 %",
        "Top 10 %",
        "Posizione media",
        "Duplicati rimossi",
    ]

    return current[
        [c for c in keep if c in current.columns]
    ]



SYSTEM_STATE_PREFIX = "__SYSTEM_STATE__"

# Dal commit del 20/08/2026 alle 22:52:07 l'ufficiale non cambia più
# appena una nuova strategia arriva prima: servono 5 conferme consecutive.
ELITE_CONFIRMATION_SYSTEM_START = pd.Timestamp("2026-08-20 22:52:07")

ELITE_SWITCH_POLICY_VERSION = "elite_switch_v2"
CHALLENGER_REQUIRED_STREAK = 8
CHALLENGER_MIN_SCORE_ADVANTAGE = 5.0
CHALLENGER_GREEN_SCORE_ADVANTAGE = 7.0
CHALLENGER_MIN_NEW_MATCHES = 10
CHALLENGER_GREEN_MIN_NEW_MATCHES = 15


def latest_real_strategy_snapshot_id():
    if not use_supabase():
        return ""
    try:
        rows = (
            supabase_client()
            .table(STRATEGY_HISTORY_TABLE)
            .select("snapshot_id,captured_at,strategy")
            .order("captured_at", desc=True)
            .limit(500)
            .execute()
            .data
            or []
        )
    except Exception:
        return ""
    for row in rows:
        strategy = str(row.get("strategy") or "")
        if not strategy.startswith(SYSTEM_STATE_PREFIX):
            return str(row.get("snapshot_id") or "")
    return ""


def load_strategy_follow_state():
    if not use_supabase():
        return None
    try:
        rows = (
            supabase_client()
            .table(STRATEGY_HISTORY_TABLE)
            .select("strategy,captured_at")
            .order("captured_at", desc=True)
            .limit(500)
            .execute()
            .data
            or []
        )
    except Exception:
        return None
    for row in rows:
        raw = str(row.get("strategy") or "")
        if raw.startswith(SYSTEM_STATE_PREFIX):
            try:
                state = json.loads(raw[len(SYSTEM_STATE_PREFIX):])
                if isinstance(state, dict):
                    return state
            except Exception:
                pass
    return None


def save_strategy_follow_state(state):
    if not use_supabase() or not isinstance(state, dict):
        return False
    payload = SYSTEM_STATE_PREFIX + json.dumps(
        state, ensure_ascii=False, separators=(",", ":")
    )
    now = datetime.now(timezone.utc)
    row = {
        "snapshot_id": now.strftime("SYSTEM_%Y%m%dT%H%M%S%f"),
        "captured_at": now.isoformat(),
        "signature": "SYSTEM_STATE",
        "rank_position": 0,
        "strategy": payload,
        "matches_count": int(state.get("official_matches", 0) or 0),
        "roi": float(state.get("official_roi", 0) or 0),
        "profit": float(state.get("official_profit", 0) or 0),
        "score": float(state.get("official_score", 0) or 0),
    }
    try:
        supabase_client().table(STRATEGY_HISTORY_TABLE).insert(row).execute()
        return True
    except Exception:
        return False


def elite_follow_timeline(df=None):
    """
    Ricostruisce ciò che l'utente vedeva dopo ogni ricerca.

    Usa esclusivamente il campo "official" salvato negli stati tecnici:
    - parte dal primo stato ufficiale consolidato del sistema a 5 conferme;
    - mantiene la stessa strategia fino a un vero cambio di "official";
    - non ricostruisce retroattivamente semafori o stati operativi con i
      criteri attuali.
    """
    columns = [
        "Dal", "Al", "Strategia", "Consolidata",
        "Indicazione attiva", "Indicazione",
    ]
    rows = fetch_all_strategy_history_rows()
    states = []

    for row in rows:
        raw = str(row.get("strategy") or "")
        if not raw.startswith(SYSTEM_STATE_PREFIX):
            continue

        try:
            state = json.loads(raw[len(SYSTEM_STATE_PREFIX):])
        except Exception:
            continue

        if not isinstance(state, dict):
            continue

        official = str(state.get("official") or "").strip()
        captured = pd.to_datetime(
            row.get("captured_at"),
            errors="coerce",
            utc=True,
        )
        if not official or pd.isna(captured):
            continue

        captured_local = (
            captured.tz_convert("Europe/Rome")
            .tz_localize(None)
        )
        if captured_local < ELITE_CONFIRMATION_SYSTEM_START:
            continue

        states.append({
            "Dal": captured_local,
            "Strategia": official,
            "Consolidata": bool(
                state.get("official_consolidated", False)
            ),
            "Switch count": int(
                state.get("switch_count", 0) or 0
            ),
        })

    if not states:
        return pd.DataFrame(columns=columns)

    ordered = (
        pd.DataFrame(states)
        .sort_values("Dal")
        .reset_index(drop=True)
    )

    # L'utente ha iniziato a seguire la versione ufficiale quando questa è
    # risultata per la prima volta consolidata. Prima di quel momento non
    # esiste ancora un consiglio Elite definitivo da simulare.
    consolidated_positions = ordered.index[
        ordered["Consolidata"].fillna(False).astype(bool)
    ].tolist()
    if not consolidated_positions:
        return pd.DataFrame(columns=columns)
    ordered = ordered.loc[
        consolidated_positions[0]:
    ].reset_index(drop=True)

    # Salviamo soltanto i veri cambi della strategia ufficiale. Gli stati
    # ripetuti, i semafori e le variazioni del challenger non modificano ciò
    # che l'utente stava seguendo.
    changes = []
    last_official = None
    for _, row in ordered.iterrows():
        official = str(row["Strategia"])
        if official == last_official:
            continue
        changes.append({
            "Dal": row["Dal"],
            "Strategia": official,
            "Consolidata": True,
            "Indicazione attiva": True,
            "Indicazione": "Strategia ufficiale mostrata dopo la ricerca",
        })
        last_official = official

    if not changes:
        return pd.DataFrame(columns=columns)

    timeline = pd.DataFrame(changes)
    timeline["Al"] = timeline["Dal"].shift(-1)
    timeline.loc[timeline.index[-1], "Al"] = (
        pd.Timestamp.now(tz="Europe/Rome").tz_localize(None)
    )

    return timeline[columns]

def simulate_dynamic_elite(df, stake=20.0, confirmed_only=False):
    """
    Simula le giocate effettuate seguendo la strategia ufficiale valida in
    ciascun periodo storico. Usa solo partite iniziate dopo il consiglio.
    """
    timeline = elite_follow_timeline(df)
    empty = pd.DataFrame()

    if df is None or df.empty or timeline.empty:
        return timeline, empty, empty

    # Considera esclusivamente la versione Elite stabile introdotta nel codice
    # il 20/08/2026 alle 22:52:07: da qui in avanti un cambio richiede cinque
    # conferme consecutive. Gli eventuali stati precedenti vengono esclusi.
    timeline = timeline[
        timeline["Al"] > ELITE_CONFIRMATION_SYSTEM_START
    ].copy()
    if timeline.empty:
        return timeline, empty, empty
    timeline["Dal"] = timeline["Dal"].where(
        timeline["Dal"] >= ELITE_CONFIRMATION_SYSTEM_START,
        ELITE_CONFIRMATION_SYSTEM_START,
    )
    timeline = timeline[
        timeline["Al"] > timeline["Dal"]
    ].reset_index(drop=True)

    closed = df[df["outcome"].isin(["V", "P"])].copy()
    if closed.empty:
        return timeline, empty, empty

    safe_time = (
        closed["time"].fillna("").astype(str).str.strip()
        if "time" in closed.columns
        else pd.Series("", index=closed.index)
    )
    safe_time = safe_time.where(
        safe_time.str.match(r"^\d{1,2}:\d{2}$"),
        "12:00",
    )
    closed["_elite_kickoff"] = pd.to_datetime(
        closed["date"].astype(str) + " " + safe_time,
        errors="coerce",
    )
    missing_kickoff = closed["_elite_kickoff"].isna()
    closed.loc[missing_kickoff, "_elite_kickoff"] = pd.to_datetime(
        closed.loc[missing_kickoff, "date"],
        errors="coerce",
    )

    selected_parts = []
    period_rows = []

    for period_number, (_, period) in enumerate(
        timeline.iterrows(),
        start=1,
    ):
        allowed = bool(period["Indicazione attiva"])
        if confirmed_only:
            allowed = allowed and bool(period["Consolidata"])

        base = closed[
            (closed["_elite_kickoff"] >= period["Dal"])
            & (closed["_elite_kickoff"] < period["Al"])
        ].copy()

        selected = (
            apply_generated_strategy_name(
                base,
                str(period["Strategia"]),
            )
            if allowed
            else base.iloc[0:0].copy()
        )

        if not selected.empty:
            selected["_elite_period"] = period_number
            selected["_elite_strategy"] = str(period["Strategia"])
            selected["_elite_advice_from"] = period["Dal"]
            selected["_elite_advice"] = str(period["Indicazione"])
            selected_parts.append(selected)

        period_rows.append({
            "Periodo": period_number,
            "Dal": period["Dal"],
            "Al": period["Al"],
            "Strategia": str(period["Strategia"]),
            "Consolidata": bool(period["Consolidata"]),
            "Indicazione": str(period["Indicazione"]),
            "Giocate": int(len(selected)),
        })

    if not selected_parts:
        return timeline, empty, pd.DataFrame(period_rows)

    bets = pd.concat(selected_parts, ignore_index=False)
    bets = bets.sort_values(
        ["_elite_kickoff", "time", "id"]
    ).copy()

    played = pd.to_numeric(
        bets.get("played_odds"),
        errors="coerce",
    )
    current = pd.to_numeric(
        bets.get("current_odds"),
        errors="coerce",
    )
    odds = played.where(played > 1, current)

    actual_stake = pd.to_numeric(
        bets.get("stake"),
        errors="coerce",
    )
    actual_profit = pd.to_numeric(
        bets.get("profit"),
        errors="coerce",
    )

    fallback_win_profit = (
        actual_profit.div(actual_stake.where(actual_stake > 0))
        * float(stake)
    )
    win_profit = (odds - 1.0) * float(stake)
    win_profit = win_profit.where(odds > 1, fallback_win_profit)

    bets["Puntata simulata €"] = float(stake)
    bets["Profitto simulato €"] = np.where(
        bets["outcome"].astype(str) == "V",
        win_profit,
        -float(stake),
    )
    bets["Profitto simulato €"] = pd.to_numeric(
        bets["Profitto simulato €"],
        errors="coerce",
    ).fillna(0.0).round(2)
    bets["Quota simulata"] = odds.round(2)

    period_summary = pd.DataFrame(period_rows)
    calculated = (
        bets.groupby("_elite_period", as_index=False)
        .agg(
            Giocate_calcolate=("id", "count"),
            Vinte=("outcome", lambda s: int((s == "V").sum())),
            **{"Profitto €": ("Profitto simulato €", "sum")},
        )
        .rename(columns={"_elite_period": "Periodo"})
    )
    period_summary = period_summary.drop(
        columns=["Giocate"], errors="ignore"
    ).merge(calculated, on="Periodo", how="left")
    period_summary["Giocate"] = pd.to_numeric(
        period_summary.pop("Giocate_calcolate"),
        errors="coerce",
    ).fillna(0).astype(int)
    period_summary["Vinte"] = pd.to_numeric(
        period_summary["Vinte"],
        errors="coerce",
    ).fillna(0).astype(int)
    period_summary["Profitto €"] = pd.to_numeric(
        period_summary["Profitto €"],
        errors="coerce",
    ).fillna(0.0).round(2)
    period_summary["Puntato €"] = (
        period_summary["Giocate"] * float(stake)
    ).round(2)
    period_summary["ROI %"] = np.where(
        period_summary["Puntato €"] > 0,
        period_summary["Profitto €"]
        / period_summary["Puntato €"] * 100.0,
        0.0,
    ).round(2)

    return timeline, bets, period_summary


def _strategy_row_by_name(definitive, strategy_name):
    if definitive is None or definitive.empty or not strategy_name:
        return None
    rows = definitive[
        definitive["Strategia"].astype(str) == str(strategy_name)
    ]
    return None if rows.empty else rows.iloc[0]


def elite_required_matches(total_closed):
    """
    Campione minimo dinamico per l'Elite:
    20% delle partite concluse, mai meno di 100 e mai più di 150.
    """
    try:
        total = max(0, int(total_closed or 0))
    except (TypeError, ValueError):
        total = 0
    return min(150, max(100, int(math.ceil(total * 0.20))))


def _eligible_initial_official(row, min_matches=100):
    if row is None:
        return False
    required = max(100, int(min_matches or 100))
    return (
        int(row.get("Partite", 0) or 0) >= required
        and int(row.get("Rilevazioni", 0) or 0) >= 10
        and "✅" in str(row.get("Validata", ""))
        and float(row.get("Stabilità %", 0) or 0) >= 66.7
    )


def _eligible_challenger(row, min_matches=100):
    if row is None:
        return False
    required = max(100, int(min_matches or 100))
    return (
        int(row.get("Partite", 0) or 0) >= required
        and int(row.get("Rilevazioni", 0) or 0) >= 10
        and "✅" in str(row.get("Validata", ""))
        and float(row.get("Stabilità %", 0) or 0) >= 66.7
    )


def update_strategy_follow_state(
    definitive,
    min_matches=100,
    closed=None,
):
    """
    Mantiene una sola Elite ufficiale e autorizza un cambio soltanto con
    evidenza nuova e indipendente.

    Una nuova pressione del pulsante con la stessa classifica non crea uno
    snapshot e quindi non conta. Anche con snapshot differenti, lo sfidante
    deve aggiungere nuove partite proprie concluse prima di poter sostituire
    l'ufficiale.
    """
    if definitive is None or definitive.empty:
        return None, "Nessuna strategia disponibile."

    latest_snapshot = latest_real_strategy_snapshot_id()
    state = load_strategy_follow_state()
    required_matches = max(100, int(min_matches or 100))

    if not state:
        eligible = definitive[
            definitive.apply(
                lambda row: _eligible_initial_official(
                    row,
                    required_matches,
                ),
                axis=1,
            )
        ]
        first = eligible.iloc[0] if not eligible.empty else definitive.iloc[0]
        state = {
            "official": str(first["Strategia"]),
            "official_score": float(first.get("Punteggio definitivo", 0) or 0),
            "official_matches": int(first.get("Partite", 0) or 0),
            "official_roi": float(first.get("ROI %", 0) or 0),
            "official_profit": float(first.get("Profitto €", 0) or 0),
            "official_status": str(first.get("Stato", "")),
            "official_consolidated": _eligible_initial_official(
                first,
                required_matches,
            ),
            "required_matches": required_matches,
            "challenger": "",
            "challenger_streak": 0,
            "challenger_start_matches": 0,
            "challenger_new_matches": 0,
            "last_processed_snapshot": latest_snapshot,
            "switch_count": 0,
            "switch_policy_version": ELITE_SWITCH_POLICY_VERSION,
        }
        save_strategy_follow_state(state)
        msg = (
            "Strategia ufficiale iniziale consolidata."
            if state["official_consolidated"]
            else "Strategia iniziale impostata, ma ancora in consolidamento."
        )
        return state, msg

    official_name = str(state.get("official") or "")
    official_row = _strategy_row_by_name(definitive, official_name)
    state["required_matches"] = required_matches

    if official_row is not None:
        state["official_score"] = float(
            official_row.get("Punteggio definitivo", 0) or 0
        )
        state["official_matches"] = int(
            official_row.get("Partite", 0) or 0
        )
        state["official_roi"] = float(
            official_row.get("ROI %", 0) or 0
        )
        state["official_profit"] = float(
            official_row.get("Profitto €", 0) or 0
        )
        state["official_status"] = str(
            official_row.get("Stato", "")
        )
        state["official_consolidated"] = _eligible_initial_official(
            official_row,
            required_matches,
        )

    # Migrazione sicura: conserviamo l'Elite attuale ma azzeriamo le vecchie
    # conferme, perché erano state raccolte con la regola precedente.
    if str(state.get("switch_policy_version") or "") != (
        ELITE_SWITCH_POLICY_VERSION
    ):
        state["switch_policy_version"] = ELITE_SWITCH_POLICY_VERSION
        state["challenger"] = ""
        state["challenger_streak"] = 0
        state["challenger_start_matches"] = 0
        state["challenger_new_matches"] = 0
        state["last_processed_snapshot"] = latest_snapshot
        save_strategy_follow_state(state)
        return (
            state,
            "Regola Elite aggiornata: ufficiale invariata e osservazione "
            "degli sfidanti ripartita da zero.",
        )

    # Lo stesso snapshot non può mai contare due volte, anche premendo
    # ripetutamente il pulsante senza nuove informazioni.
    if latest_snapshot and latest_snapshot == str(
        state.get("last_processed_snapshot") or ""
    ):
        save_strategy_follow_state(state)
        return state, "Nessun dato nuovo: stato Elite invariato."

    official_health = {
        "status": "⚪ DATI INSUFFICIENTI",
        "roi50": 0.0,
    }
    if (
        closed is not None
        and not closed.empty
        and official_name
    ):
        official_selected = apply_generated_strategy_name(
            closed,
            official_name,
        )
        official_health = official_operational_status(
            official_selected
        )

    official_is_green = str(
        official_health.get("status") or ""
    ).startswith("🟢")
    required_advantage = (
        CHALLENGER_GREEN_SCORE_ADVANTAGE
        if official_is_green
        else CHALLENGER_MIN_SCORE_ADVANTAGE
    )
    required_new_matches = (
        CHALLENGER_GREEN_MIN_NEW_MATCHES
        if official_is_green
        else CHALLENGER_MIN_NEW_MATCHES
    )

    official_score = float(state.get("official_score", 0) or 0)
    challengers = definitive[
        definitive["Strategia"].astype(str) != official_name
    ].copy()
    if not challengers.empty:
        challengers = challengers[
            challengers.apply(
                lambda row: _eligible_challenger(
                    row,
                    required_matches,
                ),
                axis=1,
            )
        ]
    if not challengers.empty:
        challengers = challengers[
            pd.to_numeric(
                challengers["Punteggio definitivo"],
                errors="coerce",
            ).fillna(0)
            >= official_score + required_advantage
        ]

    def reset_challenger():
        state["challenger"] = ""
        state["challenger_streak"] = 0
        state["challenger_start_matches"] = 0
        state["challenger_new_matches"] = 0
        state["last_processed_snapshot"] = latest_snapshot

    if challengers.empty:
        reset_challenger()
        save_strategy_follow_state(state)
        return (
            state,
            "Nessuno sfidante ha prove sufficienti: continua con "
            "l'Elite attuale.",
        )

    best = challengers.sort_values(
        ["Punteggio definitivo", "Rilevazioni", "Partite"],
        ascending=[False, False, False],
    ).iloc[0]
    challenger_name = str(best["Strategia"])
    challenger_matches = int(best.get("Partite", 0) or 0)

    challenger_health = {
        "status": "⚪ DATI INSUFFICIENTI",
        "roi50": 0.0,
    }
    if closed is not None and not closed.empty:
        challenger_selected = apply_generated_strategy_name(
            closed,
            challenger_name,
        )
        challenger_health = official_operational_status(
            challenger_selected
        )

    # Uno sfidante in perdita recente non può accumulare conferme.
    challenger_roi50 = float(
        challenger_health.get("roi50", 0) or 0
    )
    challenger_is_red = str(
        challenger_health.get("status") or ""
    ).startswith("🔴")
    if challenger_roi50 <= 0.0 or challenger_is_red:
        reset_challenger()
        save_strategy_follow_state(state)
        return (
            state,
            "Lo sfidante migliore non conferma risultati recenti positivi: "
            "Elite invariata.",
        )

    if challenger_name == str(state.get("challenger") or ""):
        state["challenger_streak"] = int(
            state.get("challenger_streak", 0) or 0
        ) + 1
    else:
        state["challenger"] = challenger_name
        state["challenger_streak"] = 1
        state["challenger_start_matches"] = challenger_matches

    baseline_matches = int(
        state.get("challenger_start_matches", challenger_matches)
        or challenger_matches
    )
    new_matches = max(0, challenger_matches - baseline_matches)
    state["challenger_new_matches"] = new_matches
    state["last_processed_snapshot"] = latest_snapshot

    enough_streak = (
        int(state["challenger_streak"])
        >= CHALLENGER_REQUIRED_STREAK
    )
    enough_new_evidence = new_matches >= required_new_matches

    if enough_streak and enough_new_evidence:
        old_official = official_name
        state["official"] = challenger_name
        state["official_score"] = float(
            best.get("Punteggio definitivo", 0) or 0
        )
        state["official_matches"] = challenger_matches
        state["official_roi"] = float(
            best.get("ROI %", 0) or 0
        )
        state["official_profit"] = float(
            best.get("Profitto €", 0) or 0
        )
        state["official_status"] = str(best.get("Stato", ""))
        state["official_consolidated"] = _eligible_initial_official(
            best,
            required_matches,
        )
        state["challenger"] = ""
        state["challenger_streak"] = 0
        state["challenger_start_matches"] = 0
        state["challenger_new_matches"] = 0
        state["switch_count"] = int(
            state.get("switch_count", 0) or 0
        ) + 1
        save_strategy_follow_state(state)
        return (
            state,
            f"Cambio Elite confermato: {old_official} → "
            f"{challenger_name}.",
        )

    save_strategy_follow_state(state)
    return (
        state,
        "Elite invariata: lo sfidante resta sotto osservazione finché "
        "non accumula abbastanza conferme e nuove partite concluse.",
    )

def strategy_follow_display_row(definitive, state, closed=None):
    """
    La posizione/punteggio rimane quello della classifica,
    ma Partite, ROI e Profitto vengono sempre ricalcolati
    sul database attuale usando la regola testuale ufficiale.
    """
    if not state:
        return None

    official_name = str(
        state.get("official") or ""
    )

    row = _strategy_row_by_name(
        definitive,
        official_name,
    )

    if row is not None:
        display = row.copy()
    else:
        display = pd.Series({
            "Strategia": official_name,
            "Stato": state.get(
                "official_status",
                "🟡 Monitorata",
            ),
            "Punteggio definitivo": state.get(
                "official_score",
                0,
            ),
            "Partite": state.get(
                "official_matches",
                0,
            ),
            "Profitto €": state.get(
                "official_profit",
                0,
            ),
            "ROI %": state.get(
                "official_roi",
                0,
            ),
        })

    if (
        closed is not None
        and not closed.empty
        and official_name
    ):
        live = apply_generated_strategy_name(
            closed,
            official_name,
        )

        live_stats = strategy_statistics(live)

        display["Partite"] = live_stats["closed"]
        display["Max partite in un giorno"] = live_stats["max_matches_per_day"]
        display["Max perdite consecutive"] = live_stats["max_losing_streak"]
        display["Vinte"] = live_stats["wins"]
        display["Perse"] = live_stats["losses"]
        display["Win rate %"] = round(
            live_stats["win_rate"],
            2,
        )
        display["Quota media"] = round(
            live_stats["avg_odds"],
            2,
        )
        display["Profitto €"] = round(
            live_stats["profit"],
            2,
        )
        display["ROI %"] = round(
            live_stats["roi"],
            2,
        )
        display["Utile medio / giocata €"] = round(
            live_stats["avg_profit_per_bet"],
            2,
        )
        display["Rendimento medio su puntata %"] = round(
            live_stats["avg_profit_per_bet_pct"],
            2,
        )

    return display



ELITE_MIN_MATCHES = 100
ELITE_MIN_OBSERVATIONS = 5
ELITE_RECENT_WINDOW = 50
ELITE_MAX_ROWS = 6

WATCH_MIN_MATCHES = 80
WATCH_MIN_OBSERVATIONS = 5
WATCH_MIN_STABILITY = 66.7
WATCH_MAX_ROWS = 6


def recent_strategy_statistics(df, window=ELITE_RECENT_WINDOW):
    if df is None or df.empty:
        return {
            "recent_matches": 0,
            "recent_profit": 0.0,
            "recent_roi": 0.0,
            "recent_avg_profit_per_bet": 0.0,
            "recent_avg_profit_per_bet_pct": 0.0,
            "recent_win_rate": 0.0,
            "recent_max_losing_streak": 0,
        }

    ordered = (
        df[df["outcome"].isin(["V", "P"])]
        .sort_values(["date", "time", "id"])
        .tail(window)
        .copy()
    )

    if ordered.empty:
        return {
            "recent_matches": 0,
            "recent_profit": 0.0,
            "recent_roi": 0.0,
            "recent_avg_profit_per_bet": 0.0,
            "recent_avg_profit_per_bet_pct": 0.0,
            "recent_win_rate": 0.0,
            "recent_max_losing_streak": 0,
        }

    s = strategy_statistics(ordered)

    return {
        "recent_matches": s["closed"],
        "recent_profit": s["profit"],
        "recent_roi": s["roi"],
        "recent_avg_profit_per_bet": s["avg_profit_per_bet"],
        "recent_avg_profit_per_bet_pct": s["avg_profit_per_bet_pct"],
        "recent_win_rate": s["win_rate"],
        "recent_max_losing_streak": s["max_losing_streak"],
    }


def build_elite_ranking(
    ranking,
    history_table,
    snapshot_count,
    selections,
    closed,
    official_state=None,
):
    """
    Crea la classifica decisionale principale.

    Regole:
    - esclude le strategie provvisorie;
    - richiede campione minimo, storico minimo e validazione positiva;
    - rimuove strategie equivalenti che scelgono le stesse partite;
    - confronta rendimento totale e ultime 50 partite;
    - penalizza perdita di stabilità e serie negative;
    - mantiene sempre visibile la strategia ufficiale, anche se oggi
      non sarebbe entrata nella Top Elite.
    """
    if ranking is None or ranking.empty:
        return pd.DataFrame()

    selections = selections or {}

    # Partiamo dalla classifica definitiva già depurata dai duplicati.
    definitive = definitive_strategy_ranking(
        ranking,
        history_table,
        snapshot_count,
        selections,
    )

    if definitive is None or definitive.empty:
        return pd.DataFrame()

    # Mappa nome strategia -> ID della classifica corrente.
    strategy_to_id = {}
    for _, row in ranking.iterrows():
        strategy_to_id[str(row.get("Strategia", ""))] = str(
            row.get("ID", "")
        )

    # Aggiungiamo metriche mancanti dal ranking originario.
    original_cols = [
        "Strategia",
        "Max perdite consecutive",
        "Peggior ROI blocco %",
        "ROI ricerca %",
        "ROI verifica %",
        "Punteggio",
        "Affidabilità campione %",
    ]
    available = [c for c in original_cols if c in ranking.columns]

    extras = ranking[available].copy()

    elite = definitive.merge(
        extras,
        on="Strategia",
        how="left",
    )

    # Calcolo recente sulle ultime 50 partite DI QUELLA strategia.
    recent_rows = []

    for _, row in elite.iterrows():
        strategy_name = str(row.get("Strategia", ""))
        sid = strategy_to_id.get(strategy_name, "")
        selected_indices = selections.get(sid, [])

        if selected_indices:
            sdf = closed.loc[
                closed.index.intersection(selected_indices)
            ].copy()
        else:
            # Dopo un refresh/deploy la mappa selections può non contenere
            # più l'ID temporaneo della strategia. Non dobbiamo mostrare
            # metriche a zero: ricostruiamo direttamente le partite usando
            # la regola testuale della strategia.
            sdf = apply_generated_strategy_name(
                closed,
                strategy_name,
            )

        rs = recent_strategy_statistics(
            sdf,
            ELITE_RECENT_WINDOW,
        )

        recent_rows.append({
            "Strategia": strategy_name,
            "Partite recenti": rs["recent_matches"],
            "ROI ultime 50 %": round(rs["recent_roi"], 2),
            "Profitto ultime 50 €": round(
                rs["recent_profit"],
                2,
            ),
            "Utile medio ultime 50 €": round(
                rs["recent_avg_profit_per_bet"],
                2,
            ),
            "Rendimento medio ultime 50 %": round(
                rs["recent_avg_profit_per_bet_pct"],
                2,
            ),
            "Win rate ultime 50 %": round(
                rs["recent_win_rate"],
                2,
            ),
            "Max perdite ultime 50": int(
                rs["recent_max_losing_streak"]
            ),
        })

    recent_df = pd.DataFrame(recent_rows)

    elite = elite.merge(
        recent_df,
        on="Strategia",
        how="left",
    )

    # --------------------------------------------------------
    # FILTRO ELITE
    # --------------------------------------------------------
    official_name = ""
    if isinstance(official_state, dict):
        official_name = str(
            official_state.get("official") or ""
        )

    elite["_is_official"] = (
        elite["Strategia"].astype(str) == official_name
    )

    elite["Partite"] = pd.to_numeric(
        elite["Partite"],
        errors="coerce",
    ).fillna(0)

    elite["Rilevazioni"] = pd.to_numeric(
        elite["Rilevazioni"],
        errors="coerce",
    ).fillna(0)

    elite["Stabilità %"] = pd.to_numeric(
        elite["Stabilità %"],
        errors="coerce",
    ).fillna(0)

    elite["ROI %"] = pd.to_numeric(
        elite["ROI %"],
        errors="coerce",
    ).fillna(0)

    elite["ROI ultime 50 %"] = pd.to_numeric(
        elite["ROI ultime 50 %"],
        errors="coerce",
    ).fillna(0)

    elite["Max perdite consecutive"] = pd.to_numeric(
        elite.get(
            "Max perdite consecutive",
            pd.Series(0, index=elite.index),
        ),
        errors="coerce",
    ).fillna(0)

    elite["Peggior ROI blocco %"] = pd.to_numeric(
        elite.get(
            "Peggior ROI blocco %",
            pd.Series(0, index=elite.index),
        ),
        errors="coerce",
    ).fillna(0)

    validated_mask = elite["Validata"].astype(str).str.contains(
        "✅",
        regex=False,
    )

    required_matches = elite_required_matches(len(closed))

    eligible_mask = (
        (elite["Partite"] >= required_matches)
        & (elite["Rilevazioni"] >= ELITE_MIN_OBSERVATIONS)
        & validated_mask
        & (elite["Stabilità %"] >= 66.7)
        & (~elite["Stato"].astype(str).str.contains("Provvisoria"))
    )

    # La strategia ufficiale rimane comunque nella schermata.
    elite = elite[
        eligible_mask | elite["_is_official"]
    ].copy()

    if elite.empty:
        return pd.DataFrame()

    # --------------------------------------------------------
    # PUNTEGGIO ELITE
    # --------------------------------------------------------
    def normalize_0_100(series, higher_is_better=True):
        s = pd.to_numeric(series, errors="coerce")
        if s.notna().sum() == 0:
            return pd.Series(
                50.0,
                index=series.index,
            )

        lo = float(s.min())
        hi = float(s.max())

        if math.isclose(lo, hi):
            out = pd.Series(
                50.0,
                index=series.index,
            )
        else:
            out = (s - lo) / (hi - lo) * 100.0

        if not higher_is_better:
            out = 100.0 - out

        return out.fillna(0.0)

    total_roi_component = normalize_0_100(
        elite["ROI %"]
    )

    recent_roi_component = normalize_0_100(
        elite["ROI ultime 50 %"]
    )

    sample_component = normalize_0_100(
        elite["Partite"]
    )

    observations_component = (
        elite["Rilevazioni"].clip(upper=15)
        / 15.0
        * 100.0
    )

    top10_component = pd.to_numeric(
        elite["Top 10 %"],
        errors="coerce",
    ).fillna(0).clip(0, 100)

    stability_component = elite[
        "Stabilità %"
    ].clip(0, 100)

    worst_block_component = normalize_0_100(
        elite["Peggior ROI blocco %"]
    )

    streak_component = normalize_0_100(
        elite["Max perdite consecutive"],
        higher_is_better=False,
    )

    definitive_component = normalize_0_100(
        elite["Punteggio definitivo"]
    )

    # Più peso alla solidità che al "colpo" del giorno.
    elite["Punteggio Elite"] = (
        definitive_component * 0.20
        + total_roi_component * 0.15
        + recent_roi_component * 0.20
        + stability_component * 0.15
        + observations_component * 0.10
        + top10_component * 0.08
        + sample_component * 0.05
        + worst_block_component * 0.04
        + streak_component * 0.03
    ).round(2)

    # Stato Elite più leggibile.
    def elite_status(row):
        if bool(row.get("_is_official", False)):
            return "🎯 Ufficiale"

        obs = int(row.get("Rilevazioni", 0) or 0)
        matches = int(row.get("Partite", 0) or 0)
        stability = float(
            row.get("Stabilità %", 0) or 0
        )
        recent_roi = float(
            row.get("ROI ultime 50 %", 0) or 0
        )

        if (
            obs >= 10
            and matches >= 100
            and stability >= 100
            and recent_roi > 0
        ):
            return "🟢 Elite forte"

        if (
            obs >= 8
            and matches >= 90
            and stability >= 66.7
        ):
            return "🟢 Elite"

        return "🟡 Candidata Elite"

    elite["Stato Elite"] = elite.apply(
        elite_status,
        axis=1,
    )

    elite = elite.sort_values(
        [
            "Punteggio Elite",
            "_is_official",
            "Rilevazioni",
            "Partite",
        ],
        ascending=[
            False,
            False,
            False,
            False,
        ],
    ).reset_index(drop=True)

    if len(elite) > ELITE_MAX_ROWS:
        groups = elite["Strategia"].map(strategy_odds_group)
        representative_indices = groups[~groups.duplicated()].index
        selected = (
            elite.index[:1]
            .union(elite.index[elite["_is_official"]])
            .union(representative_indices)
        )
        remaining = elite.index.difference(selected, sort=False)
        slots = max(0, ELITE_MAX_ROWS - len(selected))
        elite = elite.loc[selected.union(remaining[:slots])].reset_index(drop=True)

    elite.insert(
        0,
        "Posizione Elite",
        range(1, len(elite) + 1),
    )

    columns = [
        "Posizione Elite",
        "Strategia",
        "Stato Elite",
        "Punteggio Elite",
        "Partite",
        "Vinte",
        "Perse",
        "Win rate %",
        "Quota media",
        "Profitto €",
        "ROI %",
        "Utile medio / giocata €",
        "Rendimento medio su puntata %",
        "Partite recenti",
        "ROI ultime 50 %",
        "Profitto ultime 50 €",
        "Utile medio ultime 50 €",
        "Rendimento medio ultime 50 %",
        "Win rate ultime 50 %",
        "Stabilità %",
        "Peggior ROI blocco %",
        "Max perdite consecutive",
        "Rilevazioni",
        "Top 5 %",
        "Top 10 %",
        "Posizione media",
        "Validata",
    ]

    return elite[
        [c for c in columns if c in elite.columns]
    ]



def build_strong_watchlist(ranking, history_table, snapshot_count, selections, closed, elite_table=None):
    """Solo strategie mature, profittevoli e non ancora Elite."""
    if ranking is None or ranking.empty:
        return pd.DataFrame()

    definitive = definitive_strategy_ranking(
        ranking, history_table, snapshot_count, selections
    )
    if definitive.empty:
        return pd.DataFrame()

    extra_cols = [
        "Strategia", "Max perdite consecutive", "Peggior ROI blocco %",
        "ROI ricerca %", "ROI verifica %", "Punteggio",
        "Affidabilità campione %"
    ]
    extras = ranking[[c for c in extra_cols if c in ranking.columns]].copy()
    watch = definitive.merge(extras, on="Strategia", how="left")

    elite_names = set()
    if elite_table is not None and not elite_table.empty:
        elite_names = set(elite_table["Strategia"].astype(str))
    watch = watch[~watch["Strategia"].astype(str).isin(elite_names)].copy()

    for col in ["Partite","Rilevazioni","Stabilità %","ROI %","Profitto €","Punteggio definitivo"]:
        watch[col] = pd.to_numeric(watch[col], errors="coerce").fillna(0)

    validated = watch["Validata"].astype(str).str.contains("✅", regex=False)
    watch = watch[
        (watch["Partite"] >= WATCH_MIN_MATCHES)
        & (watch["Rilevazioni"] >= WATCH_MIN_OBSERVATIONS)
        & (watch["Stabilità %"] >= WATCH_MIN_STABILITY)
        & (watch["ROI %"] > 0)
        & (watch["Profitto €"] > 0)
        & validated
    ].copy()

    if watch.empty:
        return pd.DataFrame()

    recent = []
    for _, row in watch.iterrows():
        name = str(row["Strategia"])
        sdf = apply_generated_strategy_name(closed, name)
        rs = recent_strategy_statistics(sdf, ELITE_RECENT_WINDOW)
        recent.append({
            "Strategia": name,
            "ROI ultime 50 %": round(rs["recent_roi"], 2),
            "Profitto ultime 50 €": round(rs["recent_profit"], 2),
            "Utile medio ultime 50 €": round(rs["recent_avg_profit_per_bet"], 2),
            "Rendimento medio ultime 50 %": round(rs["recent_avg_profit_per_bet_pct"], 2),
            "Win rate ultime 50 %": round(rs["recent_win_rate"], 2),
        })

    watch = watch.merge(pd.DataFrame(recent), on="Strategia", how="left")
    watch["_recent_ok"] = (pd.to_numeric(watch["ROI ultime 50 %"], errors="coerce").fillna(0) > 0).astype(int)
    watch = watch.sort_values(
        ["_recent_ok","Punteggio definitivo","Stabilità %","Rilevazioni","Partite"],
        ascending=[False,False,False,False,False]
    ).head(WATCH_MAX_ROWS).reset_index(drop=True)

    # La Classifica Definitiva contiene già una colonna "Posizione".
    # Nella watchlist vogliamo ricalcolare la posizione specifica di questa
    # tabella, quindi rimuoviamo prima l'eventuale colonna preesistente.
    watch = watch.drop(
        columns=["Posizione"],
        errors="ignore",
    )

    watch.insert(
        0,
        "Posizione",
        range(1, len(watch) + 1),
    )
    watch["Stato"] = watch["ROI ultime 50 %"].apply(
        lambda x: "🟢 Vicina all'Elite" if float(x or 0) > 0 else "🟡 Solida, recente da verificare"
    )

    cols = [
        "Posizione","Strategia","Stato","Partite","Vinte","Perse","Win rate %",
        "Quota media","Profitto €","ROI %","Utile medio / giocata €",
        "Rendimento medio su puntata %","ROI ultime 50 %","Profitto ultime 50 €",
        "Utile medio ultime 50 €","Rendimento medio ultime 50 %",
        "Win rate ultime 50 %","Stabilità %","Rilevazioni","Top 10 %","Validata",
        "Punteggio definitivo"
    ]
    return watch[[c for c in cols if c in watch.columns]]


def elite_decision_message(elite, official_state):
    if elite is None or elite.empty:
        return ""

    best = elite.iloc[0]
    official_name = ""

    if isinstance(official_state, dict):
        official_name = str(
            official_state.get("official") or ""
        )

    if str(best.get("Strategia", "")) == official_name:
        return (
            "✅ La strategia ufficiale è anche la migliore "
            "della Classifica Elite: nessun motivo per cambiare."
        )

    return (
        f'🧪 Miglior alternativa Elite: '
        f'{best.get("Strategia", "")}. '
        f'Non cambia automaticamente la strategia ufficiale: '
        f'deve superarla secondo le regole delle conferme consecutive.'
    )



def human_strategy_name(strategy_name):
    """Rende leggibili le condizioni dinamiche senza cambiare i nomi interni."""
    name = str(strategy_name or "")
    name = name.replace(
        "Allibramento < media",
        "Allibramento valore < media della partita"
    )
    name = name.replace(
        "Allibramento > media",
        "Allibramento valore > media della partita"
    )
    return name


def add_human_strategy_column(df):
    if df is None or df.empty or "Strategia" not in df.columns:
        return df
    out = df.copy()
    out["Strategia"] = out["Strategia"].map(human_strategy_name)
    return out


def add_allibramento_explanation_columns(df):
    """Aggiunge i valori operativi ALLB per capire il confronto con la media."""
    if df is None or df.empty:
        return df

    out = df.copy()
    allb_value = pd.to_numeric(out.get("allibramento_value"), errors="coerce")
    allb_avg = pd.to_numeric(out.get("allibramento_avg"), errors="coerce")

    out["Valore ALLB"] = allb_value.round(2)
    out["Media ALLB"] = allb_avg.round(2)
    out["Δ ALLB"] = (allb_value - allb_avg).round(2)

    def allb_check(row):
        value = row.get("Valore ALLB")
        avg = row.get("Media ALLB")
        if pd.isna(value) or pd.isna(avg):
            return ""
        if float(value) < float(avg):
            return f"✅ {float(value):.2f} < {float(avg):.2f}"
        if float(value) > float(avg):
            return f"❌ {float(value):.2f} > {float(avg):.2f}"
        return f"➖ {float(value):.2f} = {float(avg):.2f}"

    out["Confronto ALLB"] = out.apply(allb_check, axis=1)
    return out




def compare_elite_stakes(matches, exploratory=False):
    work = matches.loc[matches["outcome"].isin(["V", "P"])].copy()
    played = pd.to_numeric(work["played_odds"], errors="coerce")
    current = pd.to_numeric(work["current_odds"], errors="coerce")
    work["quota"] = played.where(np.isfinite(played) & (played > 1), current)
    work["giorno"] = pd.to_datetime(work["date"], errors="coerce").dt.normalize()
    work = work.loc[
        np.isfinite(work["quota"]) & (work["quota"] > 1) & work["giorno"].notna()
    ].sort_values("giorno")
    excluded = len(matches) - len(work)
    if len(work) < 60:
        return None

    # Keep every match from the same day on one side of the split.
    cutoff = work["giorno"].iloc[int(len(work) * 0.70)]
    if exploratory:
        research_odds = work.loc[work["giorno"] < cutoff, "quota"]
        counts = research_odds.value_counts().sort_index()
        running = counts.cumsum()
        eligible = running.loc[running.between(15, len(research_odds) - 15)]
        if eligible.empty:
            return None
        threshold = (eligible - len(research_odds) / 2).abs().idxmin()
        work["fascia"] = pd.cut(
            work["quota"],
            bins=[1, threshold, np.inf],
            labels=[f"Fino a {threshold:g}", f"Oltre {threshold:g}"],
        )
    else:
        work["fascia"] = pd.cut(
            work["quota"],
            bins=[1, 1.30, 1.40, 1.50, np.inf],
            labels=["1,01–1,30", "1,31–1,40", "1,41–1,50", "Oltre 1,50"],
        )
    work["rendimento"] = np.where(work["outcome"].eq("V"), work["quota"] - 1, -1.0)
    research = work.loc[work["giorno"] < cutoff]
    validation = work.loc[work["giorno"] >= cutoff].copy()
    if min(len(research), len(validation)) < 30:
        return None

    bands = research.groupby("fascia", observed=False)["rendimento"].agg(
        partite="size", roi="mean", deviazione="std"
    )
    if exploratory:
        bands["puntata"] = 20.0
        if not np.isclose(bands["roi"].iloc[0], bands["roi"].iloc[1]):
            bands.loc[bands["roi"].idxmax(), "puntata"] = 25.0
            bands.loc[bands["roi"].idxmin(), "puntata"] = 15.0
    else:
        margin = 2 * bands["deviazione"] / np.sqrt(bands["partite"].replace(0, np.nan))
        sufficient = bands["partite"].ge(30)
        bands["puntata"] = np.select(
            [sufficient & (bands["roi"] > margin), sufficient & (bands["roi"] < -margin)],
            [25.0, 15.0],
            default=20.0,
        )
    validation["variabile"] = validation["fascia"].map(bands["puntata"]).astype(float)
    validation["fissa"] = 20.0
    validation["utile_fisso"] = (validation["rendimento"] * validation["fissa"]).round(2)
    validation["utile_variabile"] = (
        validation["rendimento"] * validation["variabile"]
    ).round(2)

    metrics = {}
    for label, stake_col, profit_col in [
        ("Fissa a 20 €", "fissa", "utile_fisso"),
        ("Variabile per quota", "variabile", "utile_variabile"),
    ]:
        invested = validation[stake_col].sum()
        profit = validation[profit_col].sum()
        daily = validation.groupby("giorno")[profit_col].sum().cumsum()
        drawdown = (daily.cummax().clip(lower=0) - daily).max()
        metrics[label] = {
            "Puntato €": invested,
            "Utile netto €": profit,
            "ROI %": 100 * profit / invested,
            "Calo massimo a fine giornata €": drawdown,
        }

    by_band = validation.groupby("fascia", observed=False).agg(
        partite_verifica=("rendimento", "size"),
        utile_fisso=("utile_fisso", "sum"),
        utile_variabile=("utile_variabile", "sum"),
    )
    bands = bands.join(by_band)
    bands["differenza"] = bands["utile_variabile"] - bands["utile_fisso"]
    return bands, metrics, research, validation, excluded


def show_elite_stake_comparison(matches):
    with st.expander("Puntate per fascia di quota"):
        mode = st.radio(
            "Metodo di confronto",
            ["Esplorativo", "Prudente"],
            horizontal=True,
            key="elite_stake_comparison_mode",
        )
        exploratory = mode == "Esplorativo"
        result = compare_elite_stakes(matches, exploratory=exploratory)
        if result is None:
            message = "Servono almeno 30 partite valide in ciascuno dei due periodi."
            if exploratory:
                message += " Il periodo di ricerca deve anche avere almeno 15 partite per fascia, con quote diverse tra le fasce."
            st.info(message)
            return

        bands, metrics, research, validation, excluded = result
        st.caption(
            f"Ricerca su {len(research)} partite fino al "
            f"{research['giorno'].max():%d/%m/%Y}. Verifica su {len(validation)} "
            f"partite dal {validation['giorno'].min():%d/%m/%Y} "
            f"al {validation['giorno'].max():%d/%m/%Y}."
        )
        difference = (
            metrics["Variabile per quota"]["Utile netto €"]
            - metrics["Fissa a 20 €"]["Utile netto €"]
        )
        st.metric("Differenza di utile rispetto ai 20 € fissi", f"{difference:+.2f} €")
        if validation["variabile"].eq(20).all():
            st.info(
                "Tutte le partite della verifica hanno una puntata di 20 € "
                "in entrambe le simulazioni. Per questo gli importi coincidono."
            )
        elif np.isclose(difference, 0):
            st.info("Le puntate cambiano, ma i due scenari producono lo stesso utile netto.")
        st.dataframe(pd.DataFrame(metrics).T.round(2), use_container_width=True)

        table = bands.assign(roi=bands["roi"] * 100).rename(columns={
            "partite": "Partite di ricerca",
            "roi": "ROI ricerca %",
            "puntata": "Puntata testata €",
            "partite_verifica": "Partite in verifica",
            "utile_fisso": "Utile con 20 €",
            "utile_variabile": "Utile variabile €",
            "differenza": "Differenza €",
        }).drop(columns="deviazione")
        st.dataframe(table.rename_axis("Quota").round(2), use_container_width=True)
        if exploratory:
            st.caption(
                "Lo storico di ricerca viene diviso in due fasce di quota di "
                "dimensione simile. La simulazione prova 25 € sulla fascia con "
                "ROI più alto e 15 € sull’altra. A parità di ROI usa 20 € su entrambe. "
                "È un confronto storico, non un’indicazione su quanto puntare."
            )
        else:
            st.caption(
                "La puntata cambia solo nelle fasce con almeno 30 partite di "
                "ricerca e un rendimento medio distante da zero più di due "
                "errori standard."
            )
        st.caption(
            "Il ROI indica l’utile per 100 € puntati. Il calo massimo misura "
            "la perdita dal picco precedente."
        )
        st.caption(
            "Simulazione sulle partite che rispettano l’Elite ufficiale attuale. "
            "La verifica riguarda soltanto la puntata: la strategia Elite può "
            "essere stata scelta anche usando quelle partite. Per la quota si usa "
            "quella giocata, se disponibile, e altrimenti quella registrata."
        )
        if excluded:
            st.caption(f"Partite escluse per data, esito o quota non validi: {excluded}.")


def monthly_strategy_statistics(df, today=None):
    if df is None or df.empty:
        return pd.DataFrame()

    work = df[df["outcome"].isin(["V", "P"])].copy()
    if work.empty:
        return pd.DataFrame()

    work["_date_dt"] = pd.to_datetime(work["date"], errors="coerce")
    today = (
        pd.Timestamp.now(tz="Europe/Rome").tz_localize(None).normalize()
        if today is None else pd.Timestamp(today).normalize()
    )
    work = work[
        work["_date_dt"].notna() & (work["_date_dt"] <= today)
    ].copy()
    if work.empty:
        return pd.DataFrame()

    work["_month"] = work["_date_dt"].dt.to_period("M")
    rows = []
    current_month = today.to_period("M")
    months = pd.period_range(work["_month"].min(), current_month, freq="M")

    for month in months:
        mdf = work[work["_month"] == month]
        s = strategy_statistics(mdf)
        month_start = month.to_timestamp()
        days_observed = today.day if month == current_month else month.days_in_month
        month_fraction = days_observed / month.days_in_month
        rows.append({
            "Mese": month_start.strftime("%m/%Y"),
            "_month_sort": month_start,
            "Stato mese": "🟡 In corso" if month == current_month else "✅ Completo",
            "Partite": s["closed"],
            "Max partite in un giorno": s["max_matches_per_day"],
            "Vinte": s["wins"],
            "Perse": s["losses"],
            "Win rate %": round(s["win_rate"], 2),
            "Quota media": round(s["avg_odds"], 2),
            "Puntato €": round(s["staked"], 2),
            "Profitto €": round(s["profit"], 2),
            "Profitto mensile proporzionato €": round(s["profit"] / month_fraction, 2),
            "Giorni considerati": days_observed,
            "_month_fraction": month_fraction,
            "_actual_profit": s["profit"],
            "ROI %": round(s["roi"], 2),
            "Utile medio / giocata €": round(s["avg_profit_per_bet"], 2),
            "Rendimento medio su puntata %": round(s["avg_profit_per_bet_pct"], 2),
            "Max perdite consecutive": s["max_losing_streak"],
        })

    result = pd.DataFrame(rows).sort_values("_month_sort").reset_index(drop=True)
    result["Profitto cumulato €"] = pd.to_numeric(
        result["Profitto €"], errors="coerce"
    ).fillna(0).cumsum().round(2)
    return result


def show_monthly_strategy_analysis(selected_df, compact=False):
    if selected_df is None or selected_df.empty:
        st.info("Nessuna partita conclusa rispetta questa selezione.")
        return

    closed_selected = selected_df[selected_df["outcome"].isin(["V", "P"])].copy()
    if closed_selected.empty:
        st.info("Nessuna partita conclusa rispetta questa selezione.")
        return

    total = strategy_statistics(closed_selected)

    if not compact:
        st.markdown("### Totale strategia")
        a,b,c,d = st.columns(4)
        a.metric("Partite", total["closed"])
        b.metric("Vinte", total["wins"])
        c.metric("Perse", total["losses"])
        d.metric("Win rate", f'{total["win_rate"]:.2f}%')

        e,f,g,h = st.columns(4)
        e.metric("Puntato", f'€ {total["staked"]:.2f}')
        f.metric("Profitto", f'€ {total["profit"]:.2f}')
        g.metric("ROI", f'{total["roi"]:.2f}%')
        h.metric("Quota media", f'{total["avg_odds"]:.2f}')

        i,j = st.columns(2)
        i.metric(
            "Utile medio per giocata",
            f'€ {total["avg_profit_per_bet"]:.2f}',
            help="Profitto totale diviso per il numero di partite concluse.",
        )
        j.metric(
            "Rendimento medio sulla puntata",
            f'{total["avg_profit_per_bet_pct"]:.2f}% su € {total["avg_stake"]:.2f}',
            help="Utile medio per giocata in percentuale sulla puntata media.",
        )

        max_daily_matches = int(total["max_matches_per_day"])
        st.metric(
            "Massimo partite in un giorno",
            max_daily_matches,
            help=(
                "È il massimo storico di partite della strategia presenti nella "
                "stessa data. Con puntata fissa da €20, il budget corrispondente è "
                f"€ {max_daily_matches * 20:.2f}."
            ),
        )

    monthly = monthly_strategy_statistics(closed_selected)
    if monthly.empty:
        st.info("Non riesco a suddividere le partite per mese.")
        return

    equivalent_months = float(monthly["_month_fraction"].sum())
    average_monthly_profit = float(monthly["_actual_profit"].sum()) / equivalent_months
    st.metric(
        "Guadagno medio mensile stimato",
        f'€ {average_monthly_profit:.2f}',
        help="Profitto effettivo totale diviso per i mesi trascorsi: ogni mese concluso vale 1; il mese corrente vale giorni trascorsi / giorni del mese. Sono inclusi i mesi senza giocate.",
    )
    st.caption(
        "La media comprende i mesi dal primo mese con risultati fino a oggi, "
        "inclusi quelli senza giocate. Il primo mese storico conta come mese intero. "
        "Il mese in corso conta in proporzione ai giorni trascorsi, incluso oggi. "
        "È una stima basata sul ritmo osservato, non un guadagno garantito."
    )

    st.markdown("### 📅 Risultati mese per mese")
    st.dataframe(
        monthly.drop(columns=["_month_sort", "_month_fraction", "_actual_profit"], errors="ignore"),
        use_container_width=True,
        hide_index=True,
    )
    st.caption(
        "Profitto € = risultato effettivo. Profitto mensile proporzionato € = "
        "per il mese in corso, profitto / giorni trascorsi × giorni totali del mese; "
        "per i mesi completi coincide con il profitto effettivo."
    )

    st.markdown("### 💰 Profitto per mese")
    st.bar_chart(monthly.set_index("Mese")[["Profitto €"]])

    if not compact:
        st.markdown("### 📈 Profitto cumulato per mese")
        st.line_chart(monthly.set_index("Mese")[["Profitto cumulato €"]])

    best = monthly.sort_values(
        ["Profitto €", "ROI %"], ascending=[False, False]
    ).iloc[0]
    worst = monthly.sort_values(
        ["Profitto €", "ROI %"], ascending=[True, True]
    ).iloc[0]

    c1,c2 = st.columns(2)
    c1.success(
        f'🏆 Miglior mese: {best["Mese"]} — € {float(best["Profitto €"]):.2f} '
        f'— ROI {float(best["ROI %"]):.2f}%'
    )
    c2.warning(
        f'📉 Peggior mese: {worst["Mese"]} — € {float(worst["Profitto €"]):.2f} '
        f'— ROI {float(worst["ROI %"]):.2f}%'
    )


def editor_form(data, prefix):
    left, right = st.columns(2)
    with left:
        data["date"] = st.text_input("Data", str(data.get("date","")), key=f"{prefix}_date")
        data["time"] = st.text_input("Ora", str(data.get("time","")), key=f"{prefix}_time")
        data["league"] = st.text_input("Campionato", str(data.get("league","")), key=f"{prefix}_league")
        data["match_name"] = st.text_input("Partita", str(data.get("match_name","")), key=f"{prefix}_match")
        data["round_name"] = st.text_input("Giornata/Fase", str(data.get("round_name","")), key=f"{prefix}_round")
        data["market"] = st.text_input("Mercato", str(data.get("market","1X2")), key=f"{prefix}_market")
        data["pick"] = st.text_input("Esito giocato", str(data.get("pick","1")), key=f"{prefix}_pick")
        data["selected_by_ale"] = st.text_input("Scelto da Ale", str(data.get("selected_by_ale","Ottimo 1")), key=f"{prefix}_ale")
        data["associated_method"] = st.text_input("Metodo associato", str(data.get("associated_method","")), key=f"{prefix}_associated")
    with right:
        for key,label in [
            ("prob_1","Prob. IA 1"),("prob_x","Prob. IA X"),("prob_2","Prob. IA 2"),
            ("fair_odds","Quota reale"),("opening_odds","Quota iniziale"),
            ("current_odds","Quota attuale"),("allibramento_value","Valore allibramento"),
            ("allibramento_avg","Allibramento medio"),("stake","Puntata (€)"),
            ("played_odds","Quota giocata")
        ]:
            data[key] = st.number_input(label, value=float(data.get(key) or 0), step=0.01, key=f"{prefix}_{key}")
        for key,label in [
            ("c_aff","C. AFF."),("flbk","FLBK"),("c_fb","C. FB."),
            ("qra_qa","QRA/QA"),("qi_qa","QI/QA"),
            ("allibramento_color","Colore allibramento"),("allb","ALLB"),
            ("mtr","MTR"),("scl","SCL"),("cal","CAL"),("status","STATUS")
        ]:
            data[key] = st.text_input(label, str(data.get(key,"")), key=f"{prefix}_{key}")
    st.markdown("#### Metodi associati")
    cols = st.columns(3)
    for i,(label,col) in enumerate(METHOD_COLUMNS.items()):
        data[col] = 1 if cols[i%3].checkbox(label, value=bool(data.get(col,0)), key=f"{prefix}_{col}") else 0
    return data


S4B_MAIN = (
    ("Oggi", "🎯 Partite da giocare", "oggi", "calendar_today"),
    ("Elite", "🧠 Trova metodo migliore", "elite", "star"),
    ("Studi", "🔬 Studi strategie", "analisi", "bar_chart"),
    ("Altro", "Altro", "altro", "more_horiz"),
)
S4B_GROUPS = (
    ("Archivio", (
        ("Database", "📋 Database"),
        ("Inserisci partita", "➕ Nuova partita"),
        ("Inserimento rapido", "⚡ Inserimento rapido"),
        ("Aggiorna risultato", "🏆 Aggiorna risultato"),
        ("Modifica o elimina", "✏️ Modifica/Elimina"),
    )),
    ("Analisi avanzate", (
        ("Analisi mensile altre strategie", "📅 Analisi mensile"),
        ("Dashboard", "📊 Dashboard"),
        ("Profitto Elite storico", "💰 Profitto Elite storico"),
        ("Analisi filtri", "🔎 Analisi filtri"),
        ("Laboratorio strategie", "🧪 Laboratorio Strategie"),
    )),
    ("Strumenti", (
        ("Aggiornamenti manuali e riepilogo", "🏠 Home"),
        ("Importa o esporta", "📥 Importa/Esporta"),
        ("Impostazioni", "⚙️ Configurazione"),
    )),
)
S4B_MAIN_IDS = {destination: section for _, destination, section, _ in S4B_MAIN}
S4B_ROUTES = set(S4B_MAIN_IDS) | {
    destination for _, entries in S4B_GROUPS for _, destination in entries
}


def open_stats4bets_page(destination):
    if destination in S4B_ROUTES:
        st.session_state["stats4bets_route"] = destination


page = st.session_state.get("stats4bets_route", S4B_MAIN[0][1])
if page not in S4B_ROUTES:
    page = S4B_MAIN[0][1]
active_section = S4B_MAIN_IDS.get(page, "altro")

st.markdown(
    """
    <style>
    .stMainBlockContainer, [data-testid="stAppViewBlockContainer"] {
        max-width:74rem;
        padding-top:calc(4.5rem + env(safe-area-inset-top, 0px)) !important;
        padding-bottom:calc(5rem + env(safe-area-inset-bottom, 0px));
    }
    [data-testid="stHeader"] { background:#080908; }
    .s4b-masthead {
        display:flex; align-items:center; justify-content:space-between;
        gap:.65rem; color:#f4f7f4;
    }
    .s4b-brand {
        display:flex; align-items:center; gap:.55rem;
        font-size:1.22rem; font-weight:760; letter-spacing:-.045em;
    }
    .s4b-logo {
        width:2.15rem; height:2.15rem; display:grid; place-items:center;
        border-radius:.65rem; background:#164734; color:#c9ee9c; flex:none;
    }
    .s4b-tag {
        background:#19352a; color:#a8e3bc; border-radius:999px;
        padding:.27rem .65rem; font-size:.73rem; font-weight:700;
        white-space:nowrap;
    }
    .st-key-s4b_navigation {
        border-bottom:1px solid #303d37;
    }
    .st-key-s4b_navigation [data-testid="stHorizontalBlock"] {
        flex-wrap:nowrap !important; gap:.25rem !important;
    }
    .st-key-s4b_navigation [data-testid="stColumn"] {
        flex:1 1 0 !important; min-width:0 !important; width:auto !important;
    }
    .st-key-s4b_navigation button {
        padding:.38rem .08rem; min-height:2.8rem; border-radius:0;
        border:0; border-bottom:2px solid transparent;
        background:transparent; color:#c3d0c9; font-weight:650;
        white-space:nowrap;
    }
    .st-key-s4b_navigation button p { font-size:clamp(.76rem, 3.45vw, .94rem); }
    .st-key-s4b_navigation button:hover {
        border-bottom-color:#77c99b; color:#eef9f0; background:#152a20;
    }
    .st-key-s4b_navigation button[kind="primary"],
    .st-key-s4b_navigation button[data-testid="stBaseButton-primary"] {
        background:transparent; color:#dbf6e2; border-bottom-color:#79d3a4;
        font-weight:760;
    }
    .st-key-s4b_navigation button:focus-visible {
        outline:2px solid #79d3a4; outline-offset:-2px;
    }
    .s4b-section {
        --s4b-highlight:#caef9f;
        display:block; padding:clamp(1.15rem, 3.25vw, 2.1rem);
        border-radius:1.25rem;
        background:linear-gradient(120deg,#112d22,#193d2e);
        color:#f5f9ed;
    }
    .s4b-section--elite { --s4b-highlight:#f5d99b; }
    .s4b-section--analisi { --s4b-highlight:#c8e6f3; }
    .s4b-section--altro { --s4b-highlight:#e3d4f3; }
    .s4b-kicker {
        display:inline-block; margin-bottom:.55rem; font-size:.72rem;
        font-weight:720; letter-spacing:.045em; color:var(--s4b-highlight);
        background:rgba(255,255,255,.10); border-radius:999px; padding:.28rem .65rem;
    }
    .s4b-section h1 {
        margin:0; padding:0; font-size:clamp(1.82rem, 6vw, 3.4rem);
        line-height:1.06; font-weight:780; letter-spacing:-.055em; color:#f5f9ed;
    }
    .s4b-section p {
        margin:.56rem 0 0; color:#dfebe3; line-height:1.4; font-size:.9rem;
    }
    .s4b-section .s4b-section-note { color:#cde2d4; font-size:.78rem; }
    [data-testid="stMetric"] {
        border:1px solid #314038; background:#131815; border-radius:1rem;
        padding:.7rem .95rem; color:#f0f6f1;
    }
    [data-testid="stMetric"] [data-testid="stMetricLabel"] { color:#bbcbbf; }
    [data-testid="stMetric"] [data-testid="stMetricValue"] {
        color:#f0f6f1; font-weight:740; letter-spacing:-.04em;
        font-variant-numeric:tabular-nums;
    }
    .st-key-s4b_overview [data-testid="stVerticalBlockBorderWrapper"],
    .st-key-s4b_overview[data-testid="stVerticalBlockBorderWrapper"],
    .st-key-s4b_tools [data-testid="stVerticalBlockBorderWrapper"] {
        background:#131815; border-color:#314038; border-radius:1rem;
    }
    .st-key-s4b_match_list { padding-bottom:.75rem; }
    .s4b-match {
        display:grid; grid-template-columns:minmax(0,1fr) auto;
        gap:.5rem .8rem; align-items:center;
        padding:.82rem .95rem; background:#131815; color:#f0f6f1;
        border:1px solid #314038; border-radius:1rem;
    }
    .s4b-match strong { display:block; line-height:1.3; overflow-wrap:anywhere; }
    .s4b-match-meta {
        color:#bbcec0; margin-top:.25rem; font-size:.8rem; overflow-wrap:anywhere;
    }
    .s4b-match-odds {
        min-width:3.4rem; text-align:center; font-weight:750; color:#bcebc6;
        background:#19352a; padding:.3rem .5rem; border-radius:.6rem;
        font-variant-numeric:tabular-nums;
    }
    .s4b-match-odds small { display:block; font-weight:550; font-size:.65rem; }
    @media (max-width:640px) {
        .stMainBlockContainer, [data-testid="stAppViewBlockContainer"] {
            padding-top:calc(4.6rem + env(safe-area-inset-top, 0px)) !important;
            padding-inline:.9rem !important;
        }
        .s4b-section { border-radius:1.05rem; }
        .s4b-section p { font-size:.85rem; }
        .s4b-section .s4b-section-note { font-size:.76rem; }
    }
    @media (max-width:360px) {
        .st-key-s4b_navigation button [data-testid="stIconMaterial"] { display:none; }
    }
    </style>
    <div class="s4b-masthead">
      <div class="s4b-brand">
        <span class="s4b-logo" aria-hidden="true">
          <svg viewBox="0 0 20 20" width="19" height="19" fill="currentColor">
            <rect x="3" y="11" width="3" height="6" rx="1"></rect>
            <rect x="8.5" y="7" width="3" height="10" rx="1"></rect>
            <rect x="14" y="3" width="3" height="14" rx="1"></rect>
          </svg>
        </span>
        <span>Strategy Bet</span>
      </div>
      <span class="s4b-tag">Analisi calcio</span>
    </div>
    """,
    unsafe_allow_html=True,
)

with st.container(key="s4b_navigation"):
    for col, (label, destination, section, icon) in zip(st.columns(4), S4B_MAIN):
        with col:
            st.button(
                f":material/{icon}: {label}",
                key=f"s4b_tab_{section}",
                type="primary" if section == active_section else "secondary",
                on_click=open_stats4bets_page,
                args=(destination,),
                use_container_width=True,
            )

S4B_SECTION_COPY = {
    "oggi": ("Oggi", "Proposte della strategia ufficiale e filtri manuali."),
    "elite": ("La tua strategia", "Stato, andamento e risultati della sola Elite ufficiale."),
    "analisi": ("Studi", "Strategie alternative, classifiche e verifiche del motore."),
    "altro": ("Strumenti", "Archivio, aggiornamenti e impostazioni."),
}


def s4b_section_header(title, section, note=""):
    kicker, subtitle = S4B_SECTION_COPY[section]
    metadata = f'<p class="s4b-section-note">{escape(note)}</p>' if note else ""
    st.markdown(
        f'<section class="s4b-section s4b-section--{section}">'
        f'<span class="s4b-kicker">{kicker}</span>'
        f'<h1>{escape(title)}</h1><p>{subtitle}</p>{metadata}</section>',
        unsafe_allow_html=True,
    )

@st.cache_resource
def s4b_collector_last_known():
    return {}


@st.cache_data(ttl=60, show_spinner=False)
def s4b_last_collector_completion():
    """Prefer the persisted success marker; use Actions as a fallback."""
    owner = secret("GITHUB_OWNER", "simonezucconi90-crypto") or "simonezucconi90-crypto"
    repo = secret("GITHUB_REPO", "-stats4bets") or "-stats4bets"
    key = (owner, repo)
    last_known = s4b_collector_last_known()
    base_url = f"https://api.github.com/repos/{owner}/{repo}/actions"
    status_url = f"https://raw.githubusercontent.com/{owner}/{repo}/collector-status/collector-status.json"
    public_headers = {"Accept": "application/vnd.github+json"}

    def parse_timestamp(value):
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.utcoffset() is None or dt > datetime.now(timezone.utc):
            raise ValueError("Invalid collector timestamp")
        return dt

    def remember(value):
        dt = parse_timestamp(value)
        latest = max(last_known.get(key, dt), dt)
        last_known[key] = latest
        return latest

    def get(url, headers=None, params=None):
        response = requests.get(url, headers=headers, params=params, timeout=(2, 3))
        response.raise_for_status()
        return response.json()

    try:
        marker = get(status_url)
        if marker.get("run_id") and marker.get("completed_at"):
            return remember(marker["completed_at"])
    except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError):
        pass

    header_options = [public_headers]
    if secret("GITHUB_TOKEN"):
        header_options.append(github_headers())
    for headers in header_options:
        try:
            runs = get(f"{base_url}/workflows/collect.yml/runs", headers, {
                "branch": "main", "status": "success", "per_page": 12,
            }).get("workflow_runs", [])
        except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError):
            continue
        for run in runs:
            if run.get("status") != "completed" or run.get("conclusion") != "success":
                continue
            try:
                jobs = get(f"{base_url}/runs/{int(run['id'])}/jobs", headers).get("jobs", [])
                for job in jobs:
                    for step in job.get("steps", []):
                        if (step.get("name") == "Estrai e salva su Supabase"
                                and step.get("conclusion") == "success"
                                and step.get("completed_at")):
                            return remember(step["completed_at"])
            except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError):
                continue
    return last_known.get(key)


def s4b_collector_update_label(completed_at):
    from zoneinfo import ZoneInfo

    if completed_at is None:
        return "Ultimo aggiornamento automatico: non disponibile"
    local = completed_at.astimezone(ZoneInfo("Europe/Rome"))
    return f"Ultimo aggiornamento automatico: {local:%d/%m alle %H:%M}"


if page == "Altro":
    s4b_section_header("Altro", "altro")
    with st.container(key="s4b_tools"):
        for heading, entries in S4B_GROUPS:
            with st.container(border=True):
                st.markdown(f"#### {heading}")
                for label, destination in entries:
                    st.button(
                        f"{label}   ›",
                        key=f"s4b_more_{destination}",
                        on_click=open_stats4bets_page,
                        args=(destination,),
                        use_container_width=True,
                    )

elif page == "⚡ Inserimento rapido":
    st.subheader("⚡ Inserimento rapido")
    st.caption("Compila solo i campi principali. Gli altri sono facoltativi.")
    record = blank_match()
    record["id"] = next_id()
    st.info(f"Nuovo ID automatico: {record['id']}")

    c1, c2 = st.columns(2)
    with c1:
        record["date"] = st.date_input("Data", value=datetime.today().date(), key="quick_date").isoformat()
        record["time"] = st.time_input("Ora", value=datetime.now().replace(second=0, microsecond=0).time(), key="quick_time").strftime("%H:%M")
        record["league"] = st.text_input("Campionato", placeholder="es. Irlanda B", key="quick_league")
        record["match_name"] = st.text_input("Partita", placeholder="Casa - Trasferta", key="quick_match")
        record["selected_by_ale"] = st.selectbox("Metodo principale", ["Ottimo 1", "Ottimo 2", "Altro"], key="quick_selected")
    with c2:
        record["market"] = st.selectbox("Mercato", ["1X2", "Over/Under", "GG/NG", "Altro"], key="quick_market")
        record["pick"] = st.selectbox("Esito giocato", ["1", "X", "2", "1X", "X2", "12", "Over 1.5", "Over 2.5", "Under 3.5", "Altro"], key="quick_pick")
        record["played_odds"] = st.number_input("Quota giocata", min_value=1.00, value=1.40, step=0.01, key="quick_odds")
        record["stake"] = st.number_input("Puntata (€)", min_value=0.0, value=20.0, step=1.0, key="quick_stake")
        record["allibramento_color"] = st.selectbox("Allibramento", ["", "VE", "GI", "VI", "RO"], key="quick_allb")

    st.markdown("### Filtri principali")
    f1, f2, f3 = st.columns(3)
    record["scl"] = f1.selectbox("SCL", ["", "VE", "GI", "VI", "RO"], key="quick_scl")
    record["mtr"] = f2.selectbox("MTR", ["", "VE", "GI", "VI", "RO"], key="quick_mtr")
    record["status"] = f3.selectbox("STATUS", ["", "VE", "GI", "VI", "RO"], key="quick_status")

    st.markdown("### Metodi associati")
    selected_methods=[]
    method_cols=st.columns(3)
    for idx,(label,column) in enumerate(METHOD_COLUMNS.items()):
        checked=method_cols[idx%3].checkbox(label,key=f"quick_{column}")
        record[column]=1 if checked else 0
        if checked: selected_methods.append(label)
    record["associated_method"]=" | ".join(selected_methods)

    with st.expander("Campi avanzati facoltativi"):
        a1,a2=st.columns(2)
        with a1:
            record["prob_1"] = st.number_input("Prob. IA 1", value=0.0, step=0.1, key="quick_prob1")
            record["prob_x"] = st.number_input("Prob. IA X", value=0.0, step=0.1, key="quick_probx")
            record["prob_2"] = st.number_input("Prob. IA 2", value=0.0, step=0.1, key="quick_prob2")
            record["fair_odds"] = st.number_input("Quota reale", value=0.0, step=0.01, key="quick_fair")
            record["opening_odds"] = st.number_input("Quota iniziale", value=0.0, step=0.01, key="quick_open")
            record["current_odds"] = st.number_input("Quota attuale", value=0.0, step=0.01, key="quick_current")
        with a2:
            record["c_aff"] = st.selectbox("C. AFF.", ["", "VE", "GI", "VI", "RO"], key="quick_caff")
            record["flbk"] = st.selectbox("FLBK", ["", "VE", "GI", "VI", "RO"], key="quick_flbk")
            record["c_fb"] = st.selectbox("C. FB.", ["", "VE", "GI", "VI", "RO"], key="quick_cfb")
            record["qra_qa"] = st.selectbox("QRA/QA", ["", "VE", "GI", "VI", "RO"], key="quick_qraqa")
            record["qi_qa"] = st.selectbox("QI/QA", ["", "VE", "GI", "VI", "RO"], key="quick_qiqa")
            record["cal"] = st.selectbox("CAL", ["", "VE", "GI", "VI", "RO"], key="quick_cal")

    if st.button("✅ Salva partita", type="primary", use_container_width=True):
        if not record["match_name"].strip():
            st.error("Inserisci il nome della partita.")
        elif not record["league"].strip():
            st.error("Inserisci il campionato.")
        else:
            record["id"] = next_id()
            insert_match(record)
            st.success(f"Partita salvata con ID {record['id']}.")
            st.balloons()

elif page == "📅 Analisi mensile":
    s4b_section_header("Analisi", "analisi")
    st.subheader("📅 Analisi mensile strategie")
    st.caption(
        "Scegli una strategia già trovata dal motore oppure costruiscila manualmente. "
        "L'app divide automaticamente profitto, ROI e risultati mese per mese."
    )

    df = get_matches()
    closed = df[df["outcome"].isin(["V", "P"])].copy() if not df.empty else pd.DataFrame(columns=ALL_COLUMNS)

    if closed.empty:
        st.info("Servono partite concluse per fare l'analisi mensile.")
    else:
        strategy_tab, manual_tab = st.tabs([
            "🏆 Strategie trovate",
            "🎛️ Strategia personalizzata",
        ])

        with strategy_tab:
            ranking_monthly = st.session_state.get("strategy_ranking_v2")
            selections_monthly = st.session_state.get("strategy_selections_v2", {})
            official_state_monthly = load_strategy_follow_state()

            if not isinstance(ranking_monthly, pd.DataFrame) or ranking_monthly.empty:
                with st.spinner("Ricostruisco le strategie disponibili..."):
                    ranking_monthly, selections_monthly = automatic_strategy_search(
                        closed,
                        min_sample=min(10, max(1, len(closed))),
                        max_filters=3,
                        top_n=50,
                        validation_ratio=0.30,
                    )
                    st.session_state["strategy_ranking_v2"] = ranking_monthly
                    st.session_state["strategy_selections_v2"] = selections_monthly

            available_names = []

            if isinstance(official_state_monthly, dict):
                official_name = str(official_state_monthly.get("official") or "")
                if official_name:
                    available_names.append(("🎯 Ufficiale", official_name))

            if isinstance(ranking_monthly, pd.DataFrame) and not ranking_monthly.empty:
                hist_monthly, snap_monthly = strategy_history_summary(
                    ranking_monthly["Strategia"].tolist(),
                    current_ranking=ranking_monthly,
                )

                definitive_monthly = definitive_strategy_ranking(
                    ranking_monthly,
                    hist_monthly,
                    snap_monthly,
                    selections_monthly,
                )

                elite_monthly = build_elite_ranking(
                    ranking=ranking_monthly,
                    history_table=hist_monthly,
                    snapshot_count=snap_monthly,
                    selections=selections_monthly,
                    closed=closed,
                    official_state=official_state_monthly,
                )

                if not elite_monthly.empty:
                    for _, row in elite_monthly.iterrows():
                        available_names.append(("🏆 Elite", str(row["Strategia"])))

                watch_monthly = build_strong_watchlist(
                    ranking_monthly,
                    hist_monthly,
                    snap_monthly,
                    selections_monthly,
                    closed,
                    elite_monthly,
                )

                if not watch_monthly.empty:
                    for _, row in watch_monthly.iterrows():
                        available_names.append(("👀 Osservazione forte", str(row["Strategia"])))

                if not definitive_monthly.empty:
                    for _, row in definitive_monthly.head(10).iterrows():
                        available_names.append(("📊 Classifica", str(row["Strategia"])))

            category_order = [
                "🏆 Elite",
                "🎯 Ufficiale",
                "👀 Osservazione forte",
                "📊 Classifica",
            ]
            available_categories = [
                category
                for category in category_order
                if any(
                    item_category == category and item_name
                    for item_category, item_name in available_names
                )
            ]

            if not available_categories:
                st.info(
                    "Non ci sono strategie disponibili. "
                    "Puoi comunque usare la scheda personalizzata."
                )
            else:
                selected_category = st.selectbox(
                    "Gruppo strategie",
                    available_categories,
                    key="monthly_strategy_category",
                )

                category_names = []
                seen_names = set()
                for category, name in available_names:
                    if (
                        category == selected_category
                        and name
                        and name not in seen_names
                    ):
                        category_names.append(name)
                        seen_names.add(name)

                option_labels = [
                    human_strategy_name(name)
                    for name in category_names
                ]
                selected_option = st.selectbox(
                    "Strategia",
                    option_labels,
                    key="monthly_strategy_select",
                )
                idx = option_labels.index(selected_option)
                selected_name = category_names[idx]

                st.info(
                    f"{selected_category} — Analizzo: "
                    + human_strategy_name(selected_name)
                )

                strategy_df = apply_generated_strategy_name(
                    closed,
                    selected_name,
                )
                show_monthly_strategy_analysis(strategy_df)

        with manual_tab:
            st.markdown("### Costruisci la strategia")
            st.caption("Stessi filtri del Laboratorio, ma con analisi mese per mese.")

            def monthly_opts(column):
                values = closed[column].dropna().astype(str).str.strip()
                return sorted(
                    v for v in values.unique()
                    if v and v.lower() not in {"nan", "none"}
                )

            a,b,c = st.columns(3)
            allb_m=a.multiselect("Allibramento",monthly_opts("allibramento_color"),key="monthly_allb")
            mtr_m=b.multiselect("MTR",monthly_opts("mtr"),key="monthly_mtr")
            scl_m=c.multiselect("SCL",monthly_opts("scl"),key="monthly_scl")

            a,b,c = st.columns(3)
            cal_m=a.multiselect("CAL",monthly_opts("cal"),key="monthly_cal")
            caff_m=b.multiselect("C. AFF.",monthly_opts("c_aff"),key="monthly_caff")
            flbk_m=c.multiselect("FLBK",monthly_opts("flbk"),key="monthly_flbk")

            a,b,c = st.columns(3)
            cfb_m=a.multiselect("C. FB.",monthly_opts("c_fb"),key="monthly_cfb")
            qra_m=b.multiselect("QRA/QA",monthly_opts("qra_qa"),key="monthly_qra")
            qi_m=c.multiselect("QI/QA",monthly_opts("qi_qa"),key="monthly_qi")

            a,b = st.columns(2)
            status_m=a.multiselect("STATUS",monthly_opts("status"),key="monthly_status")
            leagues_m=b.multiselect("Campionati",monthly_opts("league"),key="monthly_leagues")

            value_negativo_m = st.checkbox(
                "Solo Value negativo",
                value=False,
                key="monthly_value_negativo",
            )
            st.caption(
                "Stessa regola del motore: quota attuale < quota reale; "
                "se la quota reale manca, Valore ALLB < Media ALLB."
            )

            odds_m=pd.to_numeric(closed["current_odds"],errors="coerce").dropna()
            probs_m=pd.to_numeric(closed["prob_1"],errors="coerce").dropna()

            a,b=st.columns(2)
            min_odds_m=a.number_input("Quota minima",value=float(odds_m.min()) if not odds_m.empty else 1.20,step=0.01,key="monthly_min_odds")
            max_odds_m=b.number_input("Quota massima",value=float(odds_m.max()) if not odds_m.empty else 2.00,step=0.01,key="monthly_max_odds")

            a,b=st.columns(2)
            min_prob_m=a.number_input("Probabilità 1 minima",value=float(probs_m.min()) if not probs_m.empty else 0.0,step=0.5,key="monthly_min_prob")
            max_prob_m=b.number_input("Probabilità 1 massima",value=float(probs_m.max()) if not probs_m.empty else 100.0,step=0.5,key="monthly_max_prob")

            ccvals_m=pd.to_numeric(closed["c_aff_count"],errors="coerce").dropna()
            use_cc_m=st.checkbox("Usa filtro C.AFF. COUNT",value=False,key="monthly_use_cc")

            if ccvals_m.empty:
                min_cc_m=max_cc_m=0
            else:
                a,b=st.columns(2)
                min_cc_m=a.number_input("C.AFF. COUNT minimo",min_value=0,value=int(ccvals_m.min()),step=1,key="monthly_min_cc")
                max_cc_m=b.number_input("C.AFF. COUNT massimo",min_value=0,value=int(ccvals_m.max()),step=1,key="monthly_max_cc")

            methods_m=st.multiselect(
                "Metodi associati richiesti",
                list(METHOD_COLUMNS),
                key="monthly_methods",
            )

            filters_m={
                "allibramento_color":allb_m,
                "mtr":mtr_m,
                "scl":scl_m,
                "cal":cal_m,
                "c_aff":caff_m,
                "flbk":flbk_m,
                "c_fb":cfb_m,
                "qra_qa":qra_m,
                "qi_qa":qi_m,
                "status":status_m,
                "league":leagues_m,
            }

            monthly_filtered=apply_strategy_filters(
                closed,
                filters_m,
                min_odds_m,
                max_odds_m,
                min_prob_m,
                max_prob_m,
            )

            if value_negativo_m:
                monthly_filtered = add_strategy_derived_columns(monthly_filtered)
                monthly_filtered = monthly_filtered[
                    monthly_filtered["_value_negative"].fillna(False).astype(bool)
                ]

            if use_cc_m and not ccvals_m.empty:
                cc_numeric_m=pd.to_numeric(monthly_filtered["c_aff_count"],errors="coerce")
                monthly_filtered=monthly_filtered[
                    (cc_numeric_m>=min_cc_m)&(cc_numeric_m<=max_cc_m)
                ]

            for method in methods_m:
                method_col=METHOD_COLUMNS[method]
                monthly_filtered=monthly_filtered[
                    pd.to_numeric(
                        monthly_filtered[method_col],
                        errors="coerce",
                    ).fillna(0)==1
                ]

            show_monthly_strategy_analysis(monthly_filtered)


elif page == "🎯 Partite da giocare":
    s4b_section_header(
        "Partite da giocare", "oggi",
        note=s4b_collector_update_label(s4b_last_collector_completion()),
    )

    df = get_matches()

    if df.empty:
        pending = pd.DataFrame(columns=ALL_COLUMNS)
    else:
        pending = df[
            ~df["outcome"].isin(["V", "P"])
        ].copy()

    def popts(col):
        # Le opzioni dei filtri vengono prese dall'intero database,
        # non solo dalle partite in attesa. In questo modo le tendine
        # restano utilizzabili anche quando pending = 0.
        if df.empty or col not in df.columns:
            return []
        vals = (
            df[col]
            .dropna()
            .astype(str)
            .str.strip()
        )
        return sorted(
            v for v in vals.unique()
            if v and v.lower() not in {"nan", "none"}
        )

    auto_tab, manual_tab = st.tabs([
        "🎯 Proposte Elite",
        "🎛️ Filtri manuali",
    ])

    with auto_tab:
        state = load_strategy_follow_state()
        official = (
            str(state.get("official") or "")
            if isinstance(state, dict)
            else ""
        )

        closed_now = (
            df[df["outcome"].isin(["V", "P"])].copy()
            if not df.empty
            else pd.DataFrame(columns=ALL_COLUMNS)
        )

        official_hist = (
            apply_generated_strategy_name(
                closed_now,
                official,
            )
            if official
            else pd.DataFrame()
        )

        official_stats = (
            strategy_statistics(official_hist)
            if not official_hist.empty
            else {"closed": 0, "profit": 0.0, "roi": 0.0}
        )

        usable = (
            bool(official)
            and official_stats["closed"] >= elite_required_matches(
                len(closed_now)
            )
            and official_stats["profit"] > 0
            and official_stats["roi"] > 0
        )

        if not official:
            st.warning(
                "Nessuna strategia ufficiale disponibile al momento."
            )
        elif not usable:
            st.warning(
                f"⚠️ Precedente ufficiale: {official}. "
                "Non viene usata automaticamente perché oggi "
                "non supera i controlli minimi."
            )
        else:
            auto = apply_generated_strategy_name(pending, official)

            with st.container(key="s4b_overview"):
                st.metric("Proposte compatibili", len(auto))
                st.caption("Strategia: " + human_strategy_name(official))
                st.caption("Quote e indicatori al primo salvataggio, non in tempo reale.")

            if auto.empty:
                st.info(
                    "Nessuna partita in attesa rispetta la strategia ufficiale."
                )
            else:
                show = add_allibramento_explanation_columns(auto.copy())
                show["Quota"] = pd.to_numeric(
                    show["current_odds"],
                    errors="coerce",
                ).round(2)

                cols = [
                    "date","time","league","match_name","Quota",
                    "Valore ALLB","Media ALLB","Δ ALLB","Confronto ALLB",
                    "allibramento_color","mtr","scl","cal",
                    "c_aff","c_aff_count","flbk","c_fb",
                    "qra_qa","qi_qa","status"
                ]

                show = show[
                    [c for c in cols if c in show.columns]
                ].rename(columns={
                    "date":"Data",
                    "time":"Ora",
                    "league":"Campionato",
                    "match_name":"Partita",
                    "allibramento_color":"ALLB",
                    "mtr":"MTR",
                    "scl":"SCL",
                    "cal":"CAL",
                    "c_aff":"C.AFF.",
                    "c_aff_count":"C.AFF. COUNT",
                    "flbk":"FLBK",
                    "c_fb":"C.FB.",
                    "qra_qa":"QRA/QA",
                    "qi_qa":"QI/QA",
                    "status":"STATUS",
                })

                show = show.sort_values(
                    ["Data", "Ora"], ascending=[False, False], na_position="last"
                )
                with st.container(key="s4b_match_list"):
                    for _, row in show.head(8).iterrows():
                        match_name = str(row.get("Partita") or "Partita")
                        date_value = pd.to_datetime(row.get("Data"), errors="coerce")
                        date_label = date_value.strftime("%d/%m") if pd.notna(date_value) else "–"
                        time_label = row.get("Ora", "")
                        league = row.get("Campionato", "")
                        quote = row.get("Quota")
                        quote_label = f"{quote:.2f}" if pd.notna(quote) else "–"
                        meta = " · ".join(
                            str(item) for item in (date_label, time_label, league)
                            if pd.notna(item) and str(item).strip()
                        )
                        st.markdown(
                            f'<article class="s4b-match"><div><strong>{escape(match_name)}</strong>'
                            f'<div class="s4b-match-meta">{escape(meta)}</div></div>'
                            f'<div class="s4b-match-odds"><small>Quota</small>{quote_label}</div></article>',
                            unsafe_allow_html=True,
                        )

                details_label = "Tabella completa e indicatori"
                if len(show) > 8:
                    details_label = f"Tutte le {len(show)} proposte e indicatori"
                with st.expander(details_label):
                    st.dataframe(
                        show[["Partita", "Ora", "Quota"] + [
                            col for col in show.columns if col not in {"Partita", "Ora", "Quota"}
                        ]],
                        use_container_width=True,
                        hide_index=True,
                    )

    with manual_tab:
        st.caption(f"Partite in attesa nell’archivio: {len(pending)}")
        with st.expander("Come leggere l’allibramento"):
            st.write(
                "Il confronto è per singola partita: il valore ALLB viene confrontato "
                "con la sua media. Nella tabella trovi valore, media e differenza."
            )
        st.markdown("### Indicatori")

        a,b,c = st.columns(3)
        allb = a.multiselect(
            "Allibramento",
            popts("allibramento_color"),
            key="play_allb",
        )
        mtr = b.multiselect(
            "MTR",
            popts("mtr"),
            key="play_mtr",
        )
        scl = c.multiselect(
            "SCL",
            popts("scl"),
            key="play_scl",
        )

        a,b,c = st.columns(3)
        cal = a.multiselect(
            "CAL",
            popts("cal"),
            key="play_cal",
        )
        caff = b.multiselect(
            "C. AFF.",
            popts("c_aff"),
            key="play_caff",
        )
        flbk = c.multiselect(
            "FLBK",
            popts("flbk"),
            key="play_flbk",
        )

        a,b,c = st.columns(3)
        cfb = a.multiselect(
            "C. FB.",
            popts("c_fb"),
            key="play_cfb",
        )
        qra = b.multiselect(
            "QRA/QA",
            popts("qra_qa"),
            key="play_qra",
        )
        qi = c.multiselect(
            "QI/QA",
            popts("qi_qa"),
            key="play_qi",
        )

        a,b = st.columns(2)
        status = a.multiselect(
            "STATUS",
            popts("status"),
            key="play_status",
        )
        leagues = b.multiselect(
            "Campionati",
            popts("league"),
            key="play_leagues",
        )

        value_negativo = st.checkbox(
            "Solo Value negativo (quota reale; fallback allibramento)",
            value=False,
            key="play_value_negativo",
        )

        st.markdown("### Quota e probabilità")

        odds = (
            pd.to_numeric(
                pending["current_odds"],
                errors="coerce",
            ).dropna()
            if not pending.empty
            else pd.Series(dtype=float)
        )

        probs = (
            pd.to_numeric(
                pending["prob_1"],
                errors="coerce",
            ).dropna()
            if not pending.empty
            else pd.Series(dtype=float)
        )

        a,b = st.columns(2)
        min_odds = a.number_input(
            "Quota minima",
            value=float(odds.min())
            if not odds.empty else 1.20,
            step=0.01,
            key="play_min_odds",
        )
        max_odds = b.number_input(
            "Quota massima",
            value=float(odds.max())
            if not odds.empty else 2.00,
            step=0.01,
            key="play_max_odds",
        )

        a,b = st.columns(2)
        min_prob = a.number_input(
            "Probabilità 1 minima",
            value=float(probs.min())
            if not probs.empty else 0.0,
            step=0.5,
            key="play_min_prob",
        )
        max_prob = b.number_input(
            "Probabilità 1 massima",
            value=float(probs.max())
            if not probs.empty else 100.0,
            step=0.5,
            key="play_max_prob",
        )

        st.markdown("### C.AFF. COUNT")

        ccvals = (
            pd.to_numeric(
                pending["c_aff_count"],
                errors="coerce",
            ).dropna()
            if not pending.empty
            else pd.Series(dtype=float)
        )

        use_cc = st.checkbox(
            "Usa filtro C.AFF. COUNT",
            value=False,
            key="play_use_cc",
        )

        if ccvals.empty:
            min_cc = 0
            max_cc = 0
            st.caption(
                "Nessun valore C.AFF. COUNT disponibile nelle partite in attesa."
            )
        else:
            a,b = st.columns(2)
            min_cc = a.number_input(
                "C.AFF. COUNT minimo",
                min_value=0,
                value=int(ccvals.min()),
                step=1,
                key="play_min_cc",
            )
            max_cc = b.number_input(
                "C.AFF. COUNT massimo",
                min_value=0,
                value=int(ccvals.max()),
                step=1,
                key="play_max_cc",
            )

        st.markdown("### Metodi associati")
        methods = st.multiselect(
            "Metodi associati richiesti",
            list(METHOD_COLUMNS),
            key="play_methods",
        )

        filters = {
            "allibramento_color": allb,
            "mtr": mtr,
            "scl": scl,
            "cal": cal,
            "c_aff": caff,
            "flbk": flbk,
            "c_fb": cfb,
            "qra_qa": qra,
            "qi_qa": qi,
            "status": status,
            "league": leagues,
        }

        if pending.empty:
            found = pending.copy()
        else:
            found = apply_strategy_filters(
                pending,
                filters,
                min_odds,
                max_odds,
                min_prob,
                max_prob,
            )
            if value_negativo:
                # Stessa definizione centralizzata del motore automatico.
                # Se fair_odds non è disponibile, usa il confronto
                # allibramento_value < allibramento_avg.
                found = add_strategy_derived_columns(found)
                found = found[
                    found["_value_negative"].fillna(False).astype(bool)
                ]
            if use_cc and not ccvals.empty:
                cc = pd.to_numeric(
                    found["c_aff_count"],
                    errors="coerce",
                )
                found = found[
                    (cc >= min_cc)
                    & (cc <= max_cc)
                ]

            for method in methods:
                col = METHOD_COLUMNS[method]
                found = found[
                    pd.to_numeric(
                        found[col],
                        errors="coerce",
                    ).fillna(0) == 1
                ]

        st.markdown("### Risultato filtro")
        st.metric(
            "Partite in attesa trovate",
            len(found),
        )

        if found.empty:
            st.info(
                "Nessuna partita in attesa rispetta tutti i filtri selezionati."
            )
        else:
            show = add_allibramento_explanation_columns(found.copy())
            show["Quota"] = pd.to_numeric(
                show["current_odds"],
                errors="coerce",
            ).round(2)
            show["Prob. 1"] = pd.to_numeric(
                show["prob_1"],
                errors="coerce",
            ).round(1)

            cols = [
                "date","time","league","match_name","Quota","Prob. 1",
                "Valore ALLB","Media ALLB","Δ ALLB","Confronto ALLB",
                "allibramento_color","mtr","scl","cal",
                "c_aff","c_aff_count","flbk","c_fb",
                "qra_qa","qi_qa","status"
            ]

            show = show[
                [c for c in cols if c in show.columns]
            ].rename(columns={
                "date":"Data",
                "time":"Ora",
                "league":"Campionato",
                "match_name":"Partita",
                "allibramento_color":"ALLB",
                "mtr":"MTR",
                "scl":"SCL",
                "cal":"CAL",
                "c_aff":"C.AFF.",
                "c_aff_count":"C.AFF. COUNT",
                "flbk":"FLBK",
                "c_fb":"C.FB.",
                "qra_qa":"QRA/QA",
                "qi_qa":"QI/QA",
                "status":"STATUS",
            })

            st.dataframe(
                show.sort_values(
                    ["Data", "Ora"],
                    ascending=[False, False],
                    na_position="last",
                ),
                use_container_width=True,
                hide_index=True,
            )


elif page == "🏠 Home":

    s4b_section_header("Gestione e riepilogo", "altro")
    st.subheader("Riepilogo")
    df = get_matches()
    s = summary(df)
    profit_col, roi_col = st.columns(2)
    profit_col.metric("Profitto", f'€ {s["profit"]:.2f}')
    roi_col.metric("ROI", f'{s["roi"]:.2f}%')

    with st.expander("Altre statistiche"):
        win_col, loss_col = st.columns(2)
        win_col.metric("Vinte", s["wins"])
        loss_col.metric("Perse", s["losses"])
        st.metric(
            "Utile medio per giocata", f'€ {s["avg_profit_per_bet"]:.2f}',
            help="Profitto totale diviso per il numero di partite concluse.",
        )
        st.metric(
            "Rendimento medio sulla puntata",
            f'{s["avg_profit_per_bet_pct"]:.2f}% su € {s["avg_stake"]:.2f}',
            help="Utile medio per giocata in percentuale sulla puntata media.",
        )
    with st.expander("↻ Aggiornamenti manuali", expanded=False):
        st.caption(f"Le raccolte sono programmate. Archivio: {storage_label()}.")
        st.caption("La quota viene bloccata al primo salvataggio. Puntata fissa: 20 €.")
        partite_col, risultati_col, refresh_col = st.columns([2, 2, 1])

        with partite_col:
            if st.button(
                "🔄 Aggiorna partite",
                type="primary",
                use_container_width=True,
            ):
                try:
                    if not github_configured():
                        raise RuntimeError(
                            "GitHub 401: configurazione assente o non valida."
                        )
                    previous_run = latest_collector_run()
                    previous_run_id = previous_run.get("id") if previous_run else None
                    trigger_collector_workflow()
                    st.success("Raccolta partite avviata.")
                    with st.spinner("Attendi circa 1-2 minuti..."):
                        result = wait_for_collector(
                            previous_run_id=previous_run_id
                        )

                    if result["ok"]:
                        st.success("✅ SESSIONE CONCLUSA — partite aggiornate.")
                        time.sleep(1)
                        st.rerun()
                    elif result["conclusion"] == "timeout":
                        st.warning("Workflow ancora in corso. Ricarica tra un minuto.")
                    else:
                        st.error(f'Errore workflow: {result["conclusion"]}')
                except Exception as exc:
                    if _github_auth_unavailable(exc):
                        try:
                            with st.spinner(
                                "GitHub non è disponibile: cerco le nuove partite "
                                "direttamente. Attendi il messaggio conclusivo…"
                            ):
                                run_collector_directly()
                            st.success(
                                "✅ SESSIONE CONCLUSA — nuove partite controllate "
                                "e archivio aggiornato."
                            )
                        except Exception as direct_exc:
                            if "Mancano i Secrets necessari" in str(direct_exc):
                                st.warning(
                                    "Il raccoglitore automatico sul server resta "
                                    "attivo e aggiorna le partite più volte al giorno. "
                                    "Il collegamento manuale GitHub deve essere "
                                    "rinnovato; l'archivio non è bloccato."
                                )
                            else:
                                st.error(
                                    "Errore aggiornamento diretto delle partite: "
                                    f"{direct_exc}"
                                )
                    else:
                        st.error(f"Errore aggiornamento partite: {exc}")

        with risultati_col:
            if st.button(
                "🏁 Aggiorna risultati e profitti",
                use_container_width=True,
            ):
                try:
                    if not github_configured():
                        raise RuntimeError(
                            "GitHub 401: configurazione assente o non valida."
                        )
                    previous_run = latest_named_workflow_run("results-update.yml")
                    trigger_named_workflow("results-update.yml")
                    st.session_state["results_workflow_previous_id"] = (
                        previous_run.get("id") if previous_run else None
                    )
                    st.session_state["results_workflow_started_at"] = time.time()
                    st.rerun()
                except Exception as exc:
                    if _github_auth_unavailable(exc):
                        try:
                            with st.spinner(
                                "GitHub non è disponibile: aggiorno i risultati "
                                "direttamente. Attendi il messaggio conclusivo…"
                            ):
                                run_results_update_directly()
                            st.success(
                                "✅ SESSIONE CONCLUSA — risultati e profitti "
                                "aggiornati direttamente."
                            )
                        except Exception as direct_exc:
                            st.error(
                                "Errore aggiornamento diretto dei risultati: "
                                f"{direct_exc}"
                            )
                    else:
                        st.error(f"Errore aggiornamento risultati: {exc}")

        with refresh_col:
            if st.button("↻ Ricarica", use_container_width=True):
                st.rerun()

    show_results_workflow_status()

    st.markdown("### Ultime partite")
    if df.empty:
        st.info("Nessuna partita salvata.")
    else:
        show = df.copy()
        show["Esito"] = show["outcome"].map({"V": "🟢 V", "P": "🔴 P"}).fillna("⏳ In attesa")
        show["Risultato"] = show["final_score"].fillna("")
        show["Quota"] = pd.to_numeric(show["current_odds"], errors="coerce").round(2)
        show["Profitto €"] = pd.to_numeric(show["profit"], errors="coerce")
        show = sort_matches_newest_first(show)

        display_columns = [
            "date", "time", "match_name", "Quota",
            "Esito", "Risultato", "Profitto €"
        ]
        show = show[display_columns].rename(columns={
            "date": "Data",
            "time": "Ora",
            "match_name": "Partita",
        })

        st.dataframe(
            show.head(20),
            use_container_width=True,
            hide_index=True,
        )

elif page == "➕ Nuova partita":
    st.subheader("➕ Nuova partita")
    with st.expander("Importa PDF Ottimo 1", expanded=True):
        import importlib

        import pdf_import

        upload_key = st.session_state.get("pdf_upload_key", "pdf_upload_0")
        previous_key = st.session_state.get("pdf_previous_upload_key")
        if previous_key:
            st.session_state.pop(previous_key, None)
        pdfs = st.file_uploader(
            "PDF delle partite", type=["pdf"], accept_multiple_files=True, key=upload_key,
        )
        if st.button("Leggi PDF", disabled=not pdfs):
            # Carica la versione su disco anche se Streamlit ha già importato il modulo.
            importlib.reload(pdf_import)
            records, warnings = [], []
            for pdf in pdfs:
                try:
                    parsed, issues = pdf_import.read_match_pdf(pdf.getvalue())
                    records.extend(parsed)
                    warnings.extend(f"{pdf.name} · {issue}" for issue in issues)
                except (ValueError, RuntimeError) as exc:
                    warnings.append(f"{pdf.name} · {exc}")
            st.session_state["pdf_import_preview"] = (records, warnings)
            st.session_state.pop("pdf_import_saved", None)
            st.session_state["pdf_previous_upload_key"] = upload_key
            st.session_state["pdf_upload_key"] = f"pdf_upload_{int(upload_key.rsplit('_', 1)[1]) + 1}"
            st.rerun()

        saved = st.session_state.get("pdf_import_saved", 0)
        if saved:
            st.success(f"Partite importate: {saved}.")
        if "pdf_import_preview" in st.session_state:
            records, warnings = st.session_state["pdf_import_preview"]
            for warning in warnings:
                st.warning(warning)
            matches = get_matches()
            seen = {pdf_import.match_key(row) for row in matches.to_dict("records")}
            pending = []
            duplicates = 0
            for record in records:
                key = pdf_import.match_key(record)
                if key in seen:
                    duplicates += 1
                elif not record["current_odds"]:
                    st.warning(f"{record['match_name']} · quota attuale 1 da verificare.")
                else:
                    pending.append(record)
                    seen.add(key)
            st.caption(f"Pronte da importare: {len(pending)} · Duplicati: {duplicates}")
            if pending:
                preview = pd.DataFrame(pending)[[
                    "date", "time", "match_name", "league", "current_odds", "fair_odds",
                    "c_fb", "allibramento_color",
                ]]
                st.dataframe(preview.rename(columns={
                    "date": "Data", "time": "Ora", "match_name": "Partita",
                    "league": "Campionato", "current_odds": "Quota attuale 1",
                    "fair_odds": "Quota reale 1", "c_fb": "CFB",
                    "allibramento_color": "Allibramento",
                }), hide_index=True)
                if st.checkbox("Mostra tutti i parametri", key="pdf_show_details"):
                    details = {
                        "date": "Data", "time": "Ora", "league": "Campionato",
                        "round_name": "Giornata/Fase", "market": "Mercato",
                        "pick": "Esito giocato", "selected_by_ale": "Pronostico",
                        "opening_odds": "Quota iniziale 1", "current_odds": "Quota attuale 1",
                        "fair_odds": "Quota reale allibrata 1", "played_odds": "Quota giocata",
                        "prob_1": "Prob. IA 1 (%)", "prob_x": "Prob. IA X (%)",
                        "prob_2": "Prob. IA 2 (%)", "c_aff": "C. AFF.",
                        "c_aff_count": "Numero C. AFF.", "flbk": "FLBK", "c_fb": "CFB",
                        "qra_qa": "QRA/QA", "qi_qa": "QI/QA", "allb": "ALLB",
                        "mtr": "MTR", "scl": "SCL", "cal": "CAL", "status": "STATUS",
                        "allibramento_color": "Colore allibramento",
                        "allibramento_value": "Valore allibramento",
                        "allibramento_avg": "Allibramento medio",
                        "associated_method": "Metodi associati", "stake": "Puntata (€)",
                    }
                    selected = st.selectbox(
                        "Partita da verificare", range(len(pending)),
                        format_func=lambda i: f"{pending[i]['match_name']} · {pending[i]['date']} {pending[i]['time']}",
                        key="pdf_details_match",
                    )
                    record = pending[selected]
                    st.dataframe(
                        pd.DataFrame([
                            (label, "—" if record[field] in (None, "") else str(record[field]))
                            for field, label in details.items()
                        ], columns=["Parametro", "Valore"]),
                        hide_index=True,
                    )
                uncertain = [
                    record["match_name"] for record in pending
                    if not all(record[field] for field in ("fair_odds", "c_fb", "allibramento_color"))
                ]
                if uncertain:
                    st.warning("Verifica quota reale, CFB o allibramento per: " + ", ".join(uncertain))
                if st.button(f"Importa {len(pending)} partite", type="primary"):
                    ids = pd.to_numeric(matches["id"], errors="coerce").dropna()
                    next_number = int(ids.max()) + 1 if not ids.empty else 1
                    imported = 0
                    try:
                        for offset, record in enumerate(pending):
                            save_record({**record, "id": f"{next_number + offset:04d}"})
                            imported += 1
                    except Exception as exc:
                        st.error(f"Importate {imported} partite. Ripeti per completare il lotto: {exc}")
                    else:
                        st.session_state["pdf_import_saved"] = imported
                        del st.session_state["pdf_import_preview"]
                        st.rerun()

    uploads = st.file_uploader("Carica uno o più screenshot", type=["png","jpg","jpeg","webp"], accept_multiple_files=True)
    if uploads and st.button("🤖 Leggi file"):
        drafts = []
        for file in uploads:
            try:
                with st.spinner(f"Lettura {file.name}..."):
                    drafts.append(extract_file(file))
            except Exception as exc:
                st.error(f"{file.name}: {exc}")
        if drafts:
            st.session_state["drafts"] = drafts
    drafts = st.session_state.get("drafts", [])
    if drafts:
        index = st.selectbox("Partita da controllare", range(len(drafts)), format_func=lambda i: f"{i+1} — {drafts[i].get('match_name') or 'Senza nome'}")
        data = editor_form(drafts[index], f"draft_{index}")
        if drafts[index].get("_ocr_text"):
            with st.expander("Testo letto dall’OCR"):
                st.text(drafts[index]["_ocr_text"])
        drafts[index] = data
        st.session_state["drafts"] = drafts
        if st.button("✅ Salva questa partita", type="primary"):
            data["id"] = next_id()
            save_record(data)
            drafts.pop(index)
            st.session_state["drafts"] = drafts
            st.success(f"Salvata con ID {data['id']}")
            st.rerun()
    elif not uploads:
        st.info("Carica uno screenshot per l’inserimento singolo.")

elif page == "📋 Database":
    st.subheader("📋 Tutte le partite")
    df = get_matches()
    if df.empty:
        st.info("Nessuna partita salvata.")
    else:
        search = st.text_input("Cerca ID, partita o campionato")
        show = df.copy()
        if search:
            mask = (
                show["id"].astype(str).str.contains(search, case=False, na=False) |
                show["match_name"].astype(str).str.contains(search, case=False, na=False) |
                show["league"].astype(str).str.contains(search, case=False, na=False)
            )
            show = show[mask]
        show["Esito"] = show["outcome"].map({"V": "🟢 V", "P": "🔴 P"}).fillna("⏳ In attesa")
        show["Risultato"] = show["final_score"].fillna("")
        show["Quota"] = pd.to_numeric(show["current_odds"], errors="coerce").round(2)
        show["Profitto €"] = pd.to_numeric(show["profit"], errors="coerce")

        show = sort_matches_newest_first(show)

        preferred = [
            "id", "date", "time", "league", "match_name",
            "Quota", "Esito", "Risultato", "Profitto €"
        ]
        remaining = [col for col in show.columns if col not in preferred]
        st.dataframe(
            show[preferred + remaining],
            use_container_width=True,
            hide_index=True,
        )

elif page == "🏆 Aggiorna risultato":
    st.subheader("🏆 Aggiorna risultato")
    df = get_matches()
    open_df = (
        sort_matches_newest_first(
            df[~df["outcome"].isin(["V", "P"])]
        )
        if not df.empty
        else df
    )
    if open_df.empty:
        st.info("Nessuna partita aperta.")
    else:
        labels = {f'{r["id"]} — {r["match_name"]}':r["id"] for _,r in open_df.iterrows()}
        selected = st.selectbox("Partita", list(labels))
        score = st.text_input("Risultato finale", placeholder="es. 2-0")
        outcome = st.radio("Esito", ["V","P"], horizontal=True)
        if st.button("💾 Aggiorna", type="primary"):
            mid = labels[selected]
            row = open_df[open_df["id"]==mid].iloc[0]
            stake = float(row["stake"] or 20)
            odds = float(row["played_odds"] or 0)
            gross = round(stake*odds,2) if outcome=="V" else 0.0
            profit = round(gross-stake,2) if outcome=="V" else -stake
            update_record(mid, {"outcome":outcome,"final_score":score,"gross_return":gross,"profit":profit})
            st.success("Risultato e profitto aggiornati.")
            st.rerun()

elif page == "✏️ Modifica/Elimina":
    st.subheader("✏️ Modifica o elimina")
    df = sort_matches_newest_first(get_matches())

    if df.empty:
        st.info("Nessuna partita.")
    else:
        labels = {
            f'{r["id"]} — {r["match_name"]}': r["id"]
            for _, r in df.iterrows()
        }

        selected = st.selectbox("Scegli partita", list(labels))
        mid = labels[selected]
        record = df[df["id"] == mid].iloc[0].to_dict()

        edited = editor_form(record, f"edit_{mid}")

        st.markdown("### 🏁 Esito e risultato")

        current_outcome = str(record.get("outcome") or "")
        outcome_options = ["", "V", "P"]
        outcome_index = (
            outcome_options.index(current_outcome)
            if current_outcome in outcome_options
            else 0
        )

        edited_outcome = st.selectbox(
            "Esito finale",
            outcome_options,
            index=outcome_index,
            format_func=lambda x: {
                "": "⏳ In attesa",
                "V": "🟢 Vinta",
                "P": "🔴 Persa",
            }.get(x, x),
            key=f"edit_{mid}_outcome",
        )

        edited_score = st.text_input(
            "Risultato finale",
            value=str(record.get("final_score") or ""),
            key=f"edit_{mid}_final_score",
        )

        stake_value = float(
            edited.get("stake")
            or record.get("stake")
            or 20.0
        )
        odds_value = float(
            edited.get("played_odds")
            or record.get("played_odds")
            or 0.0
        )

        if edited_outcome == "V":
            calculated_gross = round(stake_value * odds_value, 2)
            calculated_profit = round(
                calculated_gross - stake_value,
                2,
            )
        elif edited_outcome == "P":
            calculated_gross = 0.0
            calculated_profit = round(-stake_value, 2)
        else:
            calculated_gross = None
            calculated_profit = None

        if edited_outcome in {"V", "P"}:
            st.info(
                f"Ricalcolo automatico → "
                f"Ritorno lordo: € {calculated_gross:.2f} • "
                f"Profitto: € {calculated_profit:.2f}"
            )
        else:
            st.caption(
                "Se imposti la partita come in attesa, "
                "ritorno lordo e profitto verranno svuotati."
            )

        c1, c2 = st.columns(2)

        if c1.button("💾 Salva modifiche", type="primary"):
            # Per correggere un esito aggiorniamo SOLO i campi necessari.
            # In questo modo Supabase non deve validare nuovamente tutta
            # la riga e non può bloccarsi per un altro campo preesistente.
            result_update = {
                "outcome": edited_outcome if edited_outcome else None,
                "final_score": (
                    edited_score.strip()
                    if edited_score.strip()
                    else None
                ),
                "gross_return": calculated_gross,
                "profit": calculated_profit,
            }

            update_record(
                mid,
                result_update,
            )

            st.success(
                "✅ Esito, risultato e profitto corretti."
            )
            st.rerun()

        if c2.button("🗑️ Elimina partita"):
            delete_record(mid)
            st.success("Partita eliminata.")
            st.rerun()

elif page == "📊 Dashboard":
    st.subheader("📊 Dashboard")

    df = get_matches()
    s = summary(df)

    row1 = st.columns(4)
    row1[0].metric("Partite", s["total"])
    row1[1].metric("Concluse", s["closed"])
    row1[2].metric("🟢 Vinte", s["wins"])
    row1[3].metric("🔴 Perse", s["losses"])

    row2 = st.columns(4)
    row2[0].metric("Win rate", f'{s["win_rate"]:.2f}%')
    row2[1].metric("💰 Profitto", f'€ {s["profit"]:.2f}')
    row2[2].metric("📈 ROI", f'{s["roi"]:.2f}%')
    row2[3].metric("Quota media", f'{s["avg_odds"]:.2f}')

    row3 = st.columns(2)
    row3[0].metric(
        "Utile medio per giocata",
        f'€ {s["avg_profit_per_bet"]:.2f}',
        help="Profitto totale diviso per il numero di partite concluse.",
    )
    row3[1].metric(
        "Rendimento medio sulla puntata",
        f'{s["avg_profit_per_bet_pct"]:.2f}% su € {s["avg_stake"]:.2f}',
        help="Utile medio per giocata in percentuale sulla puntata media.",
    )

    closed = (
        df[df["outcome"].isin(["V", "P"])].copy()
        if not df.empty
        else df
    )

    if not closed.empty:
        closed["_date_sort"] = pd.to_datetime(
            closed["date"],
            errors="coerce"
        )
        closed["_time_sort"] = closed["time"].fillna("").astype(str)
        closed["_id_sort"] = closed["id"].astype(str)

        closed = closed.sort_values(
            ["_date_sort", "_time_sort", "_id_sort"],
            ascending=[True, True, True],
            na_position="last",
        ).copy()

        closed["profit"] = pd.to_numeric(
            closed["profit"],
            errors="coerce"
        ).fillna(0.0)

        closed["profitto_cumulato"] = (
            closed["profit"].cumsum().round(2)
        )

        closed["Giocata"] = range(1, len(closed) + 1)

        # Media cumulativa della curva del profitto:
        # ogni punto è la media di tutti i punti del profitto cumulato
        # fino a quella giocata.
        closed["Media cumulativa"] = (
            closed["profitto_cumulato"]
            .expanding()
            .mean()
            .round(2)
        )

        st.markdown("### 📈 Andamento profitto cumulato")

        st.line_chart(
            closed.set_index("Giocata")[
                ["profitto_cumulato", "Media cumulativa"]
            ]
        )

        ultimo_profitto = float(
            closed["profitto_cumulato"].iloc[-1]
        )
        profitto_dashboard = round(float(s["profit"]), 2)

        if round(ultimo_profitto, 2) != profitto_dashboard:
            st.error(
                "⚠️ Controllo grafico: il profitto finale del grafico "
                f"({ultimo_profitto:.2f} €) non coincide con quello della "
                f"Dashboard ({profitto_dashboard:.2f} €)."
            )
        else:
            st.caption(
                f"✅ Ultimo punto del grafico = profitto totale: "
                f"{profitto_dashboard:.2f} €"
            )

elif page == "🔎 Analisi filtri":
    st.subheader("🔎 Analisi filtri")
    df = get_matches()
    if df.empty:
        st.info("Nessun dato.")
    else:
        c1,c2,c3 = st.columns(3)
        allb = c1.multiselect("Allibramento", sorted(df["allibramento_color"].dropna().astype(str).unique()))
        scl = c2.multiselect("Scala", sorted(df["scl"].dropna().astype(str).unique()))
        mtr = c3.multiselect("Metrica", sorted(df["mtr"].dropna().astype(str).unique()))
        methods = st.multiselect("Metodi associati", list(METHOD_COLUMNS))
        filtered = df.copy()
        if allb: filtered = filtered[filtered["allibramento_color"].isin(allb)]
        if scl: filtered = filtered[filtered["scl"].isin(scl)]
        if mtr: filtered = filtered[filtered["mtr"].isin(mtr)]
        for method in methods:
            filtered = filtered[filtered[METHOD_COLUMNS[method]]==1]
        s = summary(filtered)
        st.dataframe(pd.DataFrame([{
            "Partite":s["total"],"Concluse":s["closed"],"Vinte":s["wins"],"Perse":s["losses"],
            "Win rate %":round(s["win_rate"],2),"Quota media":round(s["avg_odds"],2),
            "Profitto €":round(s["profit"],2),"ROI %":round(s["roi"],2),
            "Utile medio / giocata €":round(s["avg_profit_per_bet"],2),
            "Rendimento medio su puntata %":round(s["avg_profit_per_bet_pct"],2)
        }]), hide_index=True, use_container_width=True)
        st.dataframe(
            sort_matches_newest_first(filtered),
            hide_index=True,
            use_container_width=True,
        )


elif page == "🧪 Laboratorio Strategie":
    st.subheader("🧪 Laboratorio Strategie")
    st.caption("Combina più condizioni e verifica profitto, ROI e partite selezionate.")

    df = get_matches()
    closed = df[df["outcome"].isin(["V", "P"])].copy() if not df.empty else df

    if closed.empty:
        st.info("Servono partite concluse per analizzare una strategia.")
    else:
        def opts(column):
            values = closed[column].dropna().astype(str).str.strip()
            return sorted(v for v in values.unique() if v and v.lower() not in {"nan", "none"})

        st.markdown("### Filtri")
        tab1, tab2, tab3 = st.tabs(["Indicatori", "Quota e probabilità", "Contesto"])

        with tab1:
            c1, c2, c3 = st.columns(3)
            allb = c1.multiselect("Allibramento", opts("allibramento_color"))
            mtr = c2.multiselect("MTR", opts("mtr"))
            scl = c3.multiselect("SCL", opts("scl"))

            c4, c5, c6 = st.columns(3)
            cal = c4.multiselect("CAL", opts("cal"))
            caff = c5.multiselect("C. AFF.", opts("c_aff"))
            flbk = c6.multiselect("FLBK", opts("flbk"))

            c7, c8, c9 = st.columns(3)
            cfb = c7.multiselect("C. FB.", opts("c_fb"))
            qra = c8.multiselect("QRA/QA", opts("qra_qa"))
            qi = c9.multiselect("QI/QA", opts("qi_qa"))

            c10, _, _ = st.columns(3)
            status = c10.multiselect("STATUS", opts("status"), key="lab_status")

            st.markdown("#### Numero comparazioni C. AFF.")

            caff_count_values = pd.to_numeric(
                closed["c_aff_count"],
                errors="coerce"
            ).dropna()

            use_caff_count = st.checkbox(
                "Usa filtro C.AFF. COUNT",
                value=False,
                key="lab_use_caff_count",
            )

            if caff_count_values.empty:
                st.info(
                    "Nel database non ci sono ancora valori C.AFF. COUNT "
                    "utilizzabili per le partite concluse."
                )
                min_caff_count = 0
                max_caff_count = 0
            else:
                cc1, cc2 = st.columns(2)

                min_caff_count = cc1.number_input(
                    "C.AFF. COUNT minimo",
                    min_value=0,
                    value=int(caff_count_values.min()),
                    step=1,
                    key="lab_caff_count_min",
                )

                max_caff_count = cc2.number_input(
                    "C.AFF. COUNT massimo",
                    min_value=0,
                    value=int(caff_count_values.max()),
                    step=1,
                    key="lab_caff_count_max",
                )

        with tab2:
            odds = pd.to_numeric(closed["current_odds"], errors="coerce").dropna()
            probs = pd.to_numeric(closed["prob_1"], errors="coerce").dropna()

            o1, o2 = st.columns(2)
            min_odds = o1.number_input("Quota minima", value=float(odds.min()) if not odds.empty else 1.0, step=0.01)
            max_odds = o2.number_input("Quota massima", value=float(odds.max()) if not odds.empty else 5.0, step=0.01)

            p1, p2 = st.columns(2)
            min_prob = p1.number_input("Probabilità 1 minima", value=float(probs.min()) if not probs.empty else 0.0, step=0.5)
            max_prob = p2.number_input("Probabilità 1 massima", value=float(probs.max()) if not probs.empty else 100.0, step=0.5)

            only_negative_value = st.checkbox(
                "Solo Value negativo",
                key="lab_only_negative_value",
                help=(
                    "Quota attuale inferiore alla quota reale. Se quest’ultima manca, "
                    "usa l’allibramento inferiore alla sua media."
                ),
            )

        with tab3:
            leagues = st.multiselect("Campionati", opts("league"))

        filters = {
            "allibramento_color": allb,
            "mtr": mtr,
            "scl": scl,
            "cal": cal,
            "c_aff": caff,
            "flbk": flbk,
            "c_fb": cfb,
            "qra_qa": qra,
            "qi_qa": qi,
            "status": status,
            "league": leagues,
        }

        filtered = apply_strategy_filters(
            closed, filters, min_odds, max_odds, min_prob, max_prob
        )

        if only_negative_value:
            filtered = add_strategy_derived_columns(filtered)
            filtered = filtered[filtered["_value_negative"]]

        if use_caff_count and not caff_count_values.empty:
            caff_count_numeric = pd.to_numeric(
                filtered["c_aff_count"],
                errors="coerce"
            )

            filtered = filtered[
                (caff_count_numeric >= min_caff_count)
                & (caff_count_numeric <= max_caff_count)
            ]

        s = summary(filtered)

        st.markdown("### Risultato")
        a, b, c, d = st.columns(4)
        a.metric("Partite", s["closed"])
        b.metric("🟢 Vinte", s["wins"])
        c.metric("🔴 Perse", s["losses"])
        d.metric("Win rate", f'{s["win_rate"]:.2f}%')

        e, f, g, h = st.columns(4)
        e.metric("Puntato", f'€ {s["staked"]:.2f}')
        f.metric("Profitto", f'€ {s["profit"]:.2f}')
        g.metric("ROI", f'{s["roi"]:.2f}%')
        h.metric("Quota media", f'{s["avg_odds"]:.2f}')

        i, j = st.columns(2)
        i.metric(
            "Utile medio per giocata",
            f'€ {s["avg_profit_per_bet"]:.2f}',
            help="Profitto totale diviso per il numero di partite concluse.",
        )
        j.metric(
            "Rendimento medio sulla puntata",
            f'{s["avg_profit_per_bet_pct"]:.2f}% su € {s["avg_stake"]:.2f}',
            help="Utile medio per giocata in percentuale sulla puntata media.",
        )

        if filtered.empty:
            st.warning("Nessuna partita rispetta tutti i filtri selezionati.")
        else:
            detail = sort_matches_newest_first(filtered)
            detail["Esito"] = detail["outcome"].map({"V": "🟢 V", "P": "🔴 P"})
            detail["Quota"] = pd.to_numeric(detail["current_odds"], errors="coerce").round(2)
            detail["Prob. 1"] = pd.to_numeric(detail["prob_1"], errors="coerce").round(1)
            detail["Profitto €"] = pd.to_numeric(detail["profit"], errors="coerce").round(2)

            shown = detail[[
                "date", "time", "league", "match_name", "Quota", "Prob. 1",
                "c_aff", "c_aff_count",
                "allibramento_color", "mtr", "scl", "cal", "status", "Esito",
                "final_score", "Profitto €"
            ]].rename(columns={
                "date": "Data",
                "time": "Ora",
                "league": "Campionato",
                "match_name": "Partita",
                "c_aff": "C.AFF.",
                "c_aff_count": "C.AFF. COUNT",
                "allibramento_color": "ALLB",
                "mtr": "MTR",
                "scl": "SCL",
                "cal": "CAL",
                "status": "STATUS",
                "final_score": "Risultato"
            })

            st.markdown("### Partite selezionate")
            st.dataframe(shown, use_container_width=True, hide_index=True)

            curve = detail.sort_values(["date", "time", "id"]).copy()
            curve["Profitto cumulato"] = pd.to_numeric(
                curve["profit"], errors="coerce"
            ).fillna(0).cumsum()
            curve["Progressivo"] = range(1, len(curve) + 1)
            st.markdown("### Andamento del profitto")
            st.line_chart(curve.set_index("Progressivo")["Profitto cumulato"])


elif page in {"🧠 Trova metodo migliore", "🔬 Studi strategie"}:
    studies_view = page == "🔬 Studi strategie"
    s4b_section_header("Studi" if studies_view else "Elite", "analisi" if studies_view else "elite")
    elite_update = st.empty()
    scheduled_result = load_scheduled_strategy_result()

    def elite_update_text(view_timestamp, automatic_timestamp):
        from zoneinfo import ZoneInfo

        for raw, label in (
            (view_timestamp, "Ultimo aggiornamento Elite"),
            (automatic_timestamp, "Ultimo ricalcolo automatico Elite"),
        ):
            if not raw:
                continue
            try:
                value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if value.tzinfo is not None:
                    local = value.astimezone(ZoneInfo("Europe/Rome"))
                    return f"{label}: {local:%d/%m alle %H:%M}"
            except (ValueError, TypeError, AttributeError):
                continue
        return "Ultimo aggiornamento Elite: non disponibile"

    automatic_elite_timestamp = (scheduled_result or {}).get("generated_at")
    df = get_matches()
    closed = df[df["outcome"].isin(["V", "P"])].copy() if not df.empty else df

    if closed.empty:
        elite_update.caption(elite_update_text(None, automatic_elite_timestamp))
        st.info("Servono partite concluse per cercare strategie.")
    else:
        default_min = min(10, max(1, len(closed)))
        min_sample = default_min
        max_filters = 3
        top_n = 50
        validation_pct = 30

        if studies_view:
            with st.expander("⚙️ Impostazioni ricerca (opzionali)", expanded=False):
                st.caption(
                    "I valori consigliati sono già impostati. Modificali soltanto "
                    "se vuoi fare una ricerca sperimentale."
                )
                min_sample = st.number_input(
                    "Campione minimo",
                    min_value=1,
                    max_value=max(1, len(closed)),
                    value=default_min,
                    step=1,
                )
                max_filters = st.selectbox(
                    "Filtri massimi",
                    [1, 2, 3],
                    index=2,
                )
                top_n = st.selectbox(
                    "Strategie analizzate dal motore",
                    [20, 50, 100],
                    index=1,
                )
                validation_pct = st.selectbox(
                    "Quota dati per verifica",
                    [20, 30, 40],
                    index=1,
                )

        if len(closed) < 30:
            st.warning(
                f"Hai solo {len(closed)} partite concluse: i risultati sono "
                "ancora esplorativi e diventeranno più affidabili con più dati."
            )

        odds_table = odds_range_analysis(closed)

        current_engine_signature = strategy_engine_signature(
            closed,
            min_sample=int(min_sample),
            max_filters=int(max_filters),
            top_n=int(top_n),
            validation_ratio=float(validation_pct) / 100.0,
        )

        if scheduled_result is not None:
            scheduled_ranking = scheduled_result["ranking"]
            scheduled_signature = scheduled_result["engine_signature"]
            session_ranking = st.session_state.get("strategy_ranking_v2")
            session_signature = st.session_state.get(
                "strategy_engine_signature_v3"
            )
            if (
                isinstance(scheduled_ranking, pd.DataFrame)
                and not scheduled_ranking.empty
                and scheduled_signature == current_engine_signature
                and (
                    not isinstance(session_ranking, pd.DataFrame)
                    or session_ranking.empty
                    or session_signature != current_engine_signature
                )
            ):
                st.session_state[
                    "strategy_ranking_v2"
                ] = scheduled_ranking.copy()
                st.session_state[
                    "strategy_selections_v2"
                ] = dict(scheduled_result["selections"])
                st.session_state[
                    "strategy_engine_signature_v3"
                ] = scheduled_signature
                st.session_state["strategy_ranking_updated_at"] = automatic_elite_timestamp
                scheduled_key = (
                    f"{scheduled_signature}:"
                    f"{scheduled_result['generated_at']}"
                )
                if (
                    st.session_state.get(
                        "scheduled_strategy_loaded_v1"
                    )
                    != scheduled_key
                ):
                    st.session_state[
                        "scheduled_strategy_loaded_v1"
                    ] = scheduled_key
                    st.success(
                        "✅ Strategia Elite aggiornata automaticamente. "
                        "Non è stato necessario avviare una nuova ricerca."
                    )

        background_state = strategy_background_state()
        with background_state["lock"]:
            background_running = bool(background_state["running"])
            background_ranking = background_state["ranking"]
            background_selections = background_state["selections"]
            background_signature = background_state["signature"]
            background_error = background_state["error"]
            background_finished_at = background_state["finished_at"]

        if (
            not background_running
            and isinstance(background_ranking, pd.DataFrame)
            and background_signature == current_engine_signature
        ):
            st.session_state["strategy_ranking_v2"] = background_ranking.copy()
            st.session_state["strategy_selections_v2"] = dict(
                background_selections or {}
            )
            st.session_state[
                "strategy_engine_signature_v3"
            ] = background_signature
            if not background_error and not background_ranking.empty:
                st.session_state["strategy_ranking_updated_at"] = background_finished_at
            st.session_state[
                "strategy_history_result"
            ] = save_strategy_snapshot(background_ranking)
            loaded_key = (
                f"{background_signature}:{background_finished_at}"
            )
            if (
                st.session_state.get("strategy_background_loaded_v1")
                != loaded_key
            ):
                st.session_state[
                    "strategy_background_loaded_v1"
                ] = loaded_key
                st.success(
                    "✅ Ricerca strategie conclusa. "
                    "I risultati aggiornati sono pronti."
                )

        shown_elite_timestamp = (
            st.session_state.get("strategy_ranking_updated_at")
            if st.session_state.get("strategy_engine_signature_v3") == current_engine_signature
            else None
        )
        elite_update.caption(elite_update_text(shown_elite_timestamp, automatic_elite_timestamp))

        previous_engine_signature = st.session_state.get(
            "strategy_engine_signature_v3"
        )

        existing_ranking = st.session_state.get(
            "strategy_ranking_v2"
        )

        database_changed = (
            isinstance(existing_ranking, pd.DataFrame)
            and not existing_ranking.empty
            and previous_engine_signature
            and previous_engine_signature
            != current_engine_signature
        )

        manual_search = st.button(
            "🔍 Cerca migliori strategie",
            type="primary",
            use_container_width=True,
        )

        if manual_search or database_changed:
            launched = start_strategy_background_search(
                closed,
                min_sample=int(min_sample),
                max_filters=int(max_filters),
                top_n=int(top_n),
                validation_ratio=float(validation_pct) / 100.0,
                signature=current_engine_signature,
            )
            if launched:
                st.success(
                    "🚀 Ricerca avviata sul server. Puoi uscire dall'app, "
                    "usare il telefono o spegnere lo schermo. Quando rientri "
                    "in questa pagina vedrai il risultato concluso."
                )
            else:
                st.info(
                    "⏳ La ricerca strategie è già in corso sul server. "
                    "Puoi uscire e tornare più tardi."
                )

        with background_state["lock"]:
            background_running = bool(background_state["running"])
            background_error = str(background_state["error"] or "")

        if background_running:
            st.info(
                "⏳ Ricerca strategie in corso sul server. "
                "Non serve lasciare aperta l'app."
            )
            if st.button(
                "🔄 Controlla se la ricerca è terminata",
                use_container_width=True,
                key="check_strategy_background_v1",
            ):
                st.rerun()
        elif background_error:
            st.error(
                "Errore durante la ricerca strategie in background: "
                f"{background_error}"
            )

        ranking = st.session_state.get(
            "strategy_ranking_v2"
        )

        selections = st.session_state.get(
            "strategy_selections_v2",
            {},
        )

        if isinstance(ranking, pd.DataFrame) and not ranking.empty:
            # I calcoli completi restano attivi, ma la pagina principale
            # mostra soltanto le informazioni operative.
            ensure_current_strategy_snapshot(ranking)
            history_table, snapshot_count = strategy_history_summary(
                ranking["Strategia"].tolist(),
                current_ranking=ranking,
            )
            definitive = definitive_strategy_ranking(
                ranking,
                history_table,
                snapshot_count,
                selections,
            )
            required_elite_matches = elite_required_matches(
                len(closed)
            )
            follow_state, follow_message = update_strategy_follow_state(
                definitive,
                min_matches=required_elite_matches,
                closed=closed,
            )
            official_row = strategy_follow_display_row(
                definitive,
                follow_state,
                closed=closed,
            )
            elite_table = build_elite_ranking(
                ranking=ranking,
                history_table=history_table,
                snapshot_count=snapshot_count,
                selections=selections,
                closed=closed,
                official_state=follow_state,
            )

            if not studies_view:
                st.markdown("### 🚦 Cosa fare adesso")
                official_name_now = ""
                health = None

                if isinstance(follow_state, dict):
                    official_name_now = str(
                        follow_state.get("official") or ""
                    )

                if official_name_now and official_row is not None:
                    official_selected_now = apply_generated_strategy_name(
                        closed,
                        official_name_now,
                    )
                    health = official_operational_status(
                        official_selected_now
                    )
                    official_currently_usable = (
                        int(official_row.get("Partite", 0) or 0)
                        >= required_elite_matches
                        and float(official_row.get("ROI %", 0) or 0) > 0
                        and float(official_row.get("Profitto €", 0) or 0) > 0
                    )

                    if (
                        not official_currently_usable
                        or health["status"].startswith("🔴")
                    ):
                        operational_label = "⛔ NON DA SEGUIRE"
                        st.error(
                            f"⛔ NON DA SEGUIRE — "
                            f"{human_strategy_name(official_name_now)}"
                        )
                    elif health["status"].startswith("🟡"):
                        operational_label = "⚠️ DA SEGUIRE CON CAUTELA"
                        st.warning(
                            f"⚠️ DA SEGUIRE CON CAUTELA — "
                            f"{human_strategy_name(official_name_now)}"
                        )
                    elif health["status"].startswith("🟢"):
                        operational_label = "✅ DA SEGUIRE"
                        st.success(
                            f"✅ DA SEGUIRE — "
                            f"{human_strategy_name(official_name_now)}"
                        )
                    else:
                        operational_label = "⚪ DATI INSUFFICIENTI"
                        st.info(
                            f"⚪ DATI INSUFFICIENTI — "
                            f"{human_strategy_name(official_name_now)}"
                        )

                    o1, o2 = st.columns(2)
                    o3, o4 = st.columns(2)
                    o1.metric(
                        "Partite",
                        int(official_row.get("Partite", 0) or 0),
                    )
                    o2.metric(
                        "ROI",
                        f'{float(official_row.get("ROI %", 0) or 0):.2f}%',
                    )
                    o3.metric(
                        "Profitto",
                        f'€ {float(official_row.get("Profitto €", 0) or 0):.2f}',
                    )
                    o4.metric(
                        "ROI ultime 50",
                        f'{float(health.get("roi50", 0) or 0):.2f}%',
                    )
                    o5, o6 = st.columns(2)
                    o5.metric(
                        "Utile medio per giocata",
                        f'€ {float(official_row.get("Utile medio / giocata €", 0) or 0):.2f}',
                    )
                    o6.metric(
                        "Rendimento medio sulla puntata",
                        f'{float(official_row.get("Rendimento medio su puntata %", 0) or 0):.2f}%',
                    )
                    official_max_daily = int(
                        official_row.get("Max partite in un giorno", 0) or 0
                    )
                    o7, o8 = st.columns(2)
                    o7.metric(
                        "Massimo partite in un giorno",
                        official_max_daily,
                    )
                    o8.metric(
                        "Budget storico con puntata €20",
                        f"€ {official_max_daily * 20:.2f}",
                    )
                    st.metric(
                        "Massimo sconfitte consecutive",
                        int(official_row.get("Max perdite consecutive", 0) or 0),
                    )
                    st.caption(
                        "La strategia ufficiale non viene sostituita automaticamente: "
                        "un'eventuale alternativa Elite deve prima superare tutte le "
                        "conferme previste."
                    )
                else:
                    operational_label = "⚪ NESSUNA UFFICIALE"
                    st.info(
                        "Non c'è ancora una strategia ufficiale consolidata da seguire."
                    )

                # Da questo aggiornamento salviamo anche l'indicazione
                # operativa. La simulazione storica potrà così rispettare non solo
                # i cambi di strategia, ma anche eventuali periodi "non da seguire".
                if isinstance(follow_state, dict):
                    operational_active = operational_label in {
                        "✅ DA SEGUIRE",
                        "⚠️ DA SEGUIRE CON CAUTELA",
                    }
                    state_needs_update = (
                        follow_state.get("operational_label")
                        != operational_label
                        or follow_state.get("operational_active")
                        is not operational_active
                    )
                    if state_needs_update:
                        follow_state = dict(follow_state)
                        follow_state["operational_label"] = operational_label
                        follow_state["operational_active"] = operational_active
                        save_strategy_follow_state(follow_state)

                # L'ufficiale deve avere sempre il proprio grafico, anche se
                # assente dalla classifica corrente o temporaneamente sospesa.
                if official_name_now:
                    st.markdown("### 📈 Andamento dell’Elite ufficiale")
                    st.caption(human_strategy_name(official_name_now))
                    official_chart_matches = apply_generated_strategy_name(
                        closed,
                        official_name_now,
                    )
                    if official_chart_matches.empty:
                        st.info(
                            "Nessuna partita conclusa disponibile per il grafico "
                            "della strategia ufficiale."
                        )
                    else:
                        official_curve = official_chart_matches.sort_values(
                            ["date", "time", "id"]
                        ).copy()
                        official_curve["Profitto cumulato"] = pd.to_numeric(
                            official_curve["profit"],
                            errors="coerce",
                        ).fillna(0).cumsum()
                        official_curve["Progressivo"] = range(
                            1, len(official_curve) + 1
                        )
                        st.line_chart(
                            official_curve.set_index("Progressivo")[
                                "Profitto cumulato"
                            ]
                        )
                        st.caption(
                            "Profitto cumulato in € di tutte le partite concluse "
                            "che rispettano l’attuale strategia ufficiale, "
                            "in ordine cronologico. Non rappresenta le sole "
                            "giocate effettivamente effettuate né lo storico "
                            "dei cambi di strategia."
                        )


                    st.markdown("### 📅 Analisi mensile della tua strategia")
                    show_monthly_strategy_analysis(official_chart_matches, compact=True)
                    show_elite_stake_comparison(official_chart_matches)

                    strategy_name = official_name_now
                    detail = official_chart_matches.sort_values(
                        ["date", "time", "id"]
                    ).copy()
                    with st.expander(
                        "📋 Partite usate nel calcolo",
                        expanded=False,
                    ):
                        detail["Esito"] = detail["outcome"].map(
                            {"V": "🟢 V", "P": "🔴 P"}
                        )
                        detail["Quota"] = pd.to_numeric(
                            detail["current_odds"],
                            errors="coerce",
                        ).round(2)
                        detail["Profitto €"] = pd.to_numeric(
                            detail["profit"],
                            errors="coerce",
                        ).round(2)
                        shown = detail[[
                            "date",
                            "time",
                            "league",
                            "match_name",
                            "Quota",
                            "Esito",
                            "final_score",
                            "Profitto €",
                        ]].rename(columns={
                            "date": "Data",
                            "time": "Ora",
                            "league": "Campionato",
                            "match_name": "Partita",
                            "final_score": "Risultato",
                        })
                        st.dataframe(
                            shown.sort_values(
                                ["Data", "Ora"],
                                ascending=[False, False],
                                na_position="last",
                            ),
                            use_container_width=True,
                            hide_index=True,
                        )

                    pending_now = (
                        df[
                            ~df["outcome"].isin(["V", "P"])
                        ].copy()
                        if not df.empty
                        else pd.DataFrame(columns=ALL_COLUMNS)
                    )
                    selected_pending = apply_generated_strategy_name(
                        pending_now,
                        strategy_name,
                    )

                    with st.expander(
                        f"⏳ Partite attuali compatibili ({len(selected_pending)})",
                        expanded=False,
                    ):
                        if selected_pending.empty:
                            st.info(
                                "Nessuna partita in attesa rispetta questa strategia."
                            )
                        else:
                            upcoming = selected_pending.copy()
                            upcoming["Quota"] = pd.to_numeric(
                                upcoming["current_odds"],
                                errors="coerce",
                            ).round(2)
                            upcoming = upcoming[[
                                "date",
                                "time",
                                "league",
                                "match_name",
                                "Quota",
                            ]].rename(columns={
                                "date": "Data",
                                "time": "Ora",
                                "league": "Campionato",
                                "match_name": "Partita",
                            })
                            st.dataframe(
                                upcoming.sort_values(
                                    ["Data", "Ora"],
                                    ascending=[False, False],
                                    na_position="last",
                                ),
                                use_container_width=True,
                                hide_index=True,
                            )

                    with st.expander("🔬 Analisi avanzata della tua strategia", expanded=False):
                        st.caption(
                            "Verifiche riferite esclusivamente all’Elite ufficiale attuale. "
                            "Le classifiche e le alternative sono nella sezione Studi."
                        )
                        if official_row is not None:
                            st.dataframe(
                                add_human_strategy_column(pd.DataFrame([official_row])),
                                use_container_width=True,
                                hide_index=True,
                            )
                        if health is not None:
                            st.write(health)
                        st.caption(follow_message)

                st.caption(
                    "Vuoi confrontare altre strategie? Apri Studi. "
                    "Qui i dati si riferiscono solo alla tua Elite ufficiale attuale, "
                    "non allo storico delle strategie cambiate o alle sole giocate reali."
                )


            else:
                official_name_now = str((follow_state or {}).get("official") or "")
                operational_label = str((follow_state or {}).get("operational_label") or "Ufficiale")
                st.markdown("### 🏆 Classifica Elite")
                st.caption(
                    "È l'unica classifica principale: contiene poche strategie mature "
                    "e stabili. Le alternative Elite restano in osservazione finché "
                    "non diventano ufficiali."
                )

                if elite_table.empty:
                    st.info(
                        "Nessuna strategia ha ancora tutti i requisiti Elite. "
                        "Il motore continua comunque a raccogliere dati."
                    )
                else:
                    elite_display = add_human_strategy_column(
                        elite_table
                    ).copy()
                    elite_display["Indicazione"] = (
                        "👀 ELITE — NON ANCORA UFFICIALE"
                    )

                    if official_name_now:
                        official_mask = (
                            elite_table["Strategia"].astype(str)
                            == official_name_now
                        )
                        elite_display.loc[
                            official_mask,
                            "Indicazione",
                        ] = operational_label

                    elite_columns = [
                        "Posizione Elite",
                        "Strategia",
                        "Indicazione",
                        "Punteggio Elite",
                        "Partite",
                        "Max partite in un giorno",
                        "ROI %",
                        "Profitto €",
                        "Utile medio / giocata €",
                        "Rendimento medio su puntata %",
                        "Stabilità %",
                        "ROI ultime 50 %",
                        "Utile medio ultime 50 €",
                        "Rendimento medio ultime 50 %",
                    ]
                    st.dataframe(
                        elite_display[
                            [
                                column
                                for column in elite_columns
                                if column in elite_display.columns
                            ]
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )
                    st.caption(
                        f"Per entrare in Elite servono almeno "
                        f"{required_elite_matches} partite concluse per strategia. "
                        f"Lo storico comprende {len(closed)} partite concluse."
                    )

                    decision_message = elite_decision_message(
                        elite_table,
                        follow_state,
                    )
                    if decision_message.startswith("✅"):
                        st.success(decision_message)
                    else:
                        st.info(decision_message)

                st.markdown("### 📈 Apri una strategia Elite")
                st.caption(
                    "Scegli una voce della Classifica Elite per vedere il suo "
                    "andamento. L'elenco mantiene lo stesso ordine della classifica."
                )

                detail_ranking = (
                    elite_table.copy()
                    if elite_table is not None and not elite_table.empty
                    else pd.DataFrame()
                )

                if detail_ranking.empty:
                    st.info(
                        "Al momento non ci sono strategie Elite disponibili da aprire."
                    )
                else:
                    ranking_ids = (
                        ranking.set_index("Strategia")["ID"].to_dict()
                        if "ID" in ranking.columns
                        else {}
                    )
                    strategy_map = {}
                    for elite_position, (_, row) in enumerate(
                        detail_ranking.iterrows(),
                        start=1,
                    ):
                        strategy_name_value = str(row["Strategia"])
                        label = (
                            f'🏆 Elite #{elite_position} — '
                            f'{human_strategy_name(strategy_name_value)}'
                        )
                        strategy_map[label] = {
                            "id": ranking_ids.get(strategy_name_value, ""),
                            "name": strategy_name_value,
                        }

                    selected_label = st.selectbox(
                        "Strategia Elite",
                        list(strategy_map.keys()),
                        key="strategy_detail_elite_v4",
                    )
                    selected_strategy = strategy_map[selected_label]
                    strategy_name = selected_strategy["name"]
                    selected_df = apply_generated_strategy_name(
                        closed,
                        strategy_name,
                    )

                    if selected_df.empty:
                        st.warning(
                            "Questa strategia non ha partite concluse nel database attuale."
                        )
                    else:
                        stats = strategy_statistics(selected_df)
                        selected_elite = detail_ranking[
                            detail_ranking["Strategia"].astype(str)
                            == strategy_name
                        ].iloc[0]
                        m1, m2 = st.columns(2)
                        m3, m4 = st.columns(2)
                        m1.metric("Partite", stats["closed"])
                        m2.metric("ROI", f'{stats["roi"]:.2f}%')
                        m3.metric("Profitto", f'€ {stats["profit"]:.2f}')
                        m4.metric(
                            "Stabilità",
                            f'{float(selected_elite.get("Stabilità %", 0) or 0):.1f}%',
                        )
                        m5, m6 = st.columns(2)
                        m5.metric(
                            "Utile medio per giocata",
                            f'€ {stats["avg_profit_per_bet"]:.2f}',
                        )
                        m6.metric(
                            "Rendimento medio sulla puntata",
                            f'{stats["avg_profit_per_bet_pct"]:.2f}% su € {stats["avg_stake"]:.2f}',
                        )
                        detail_max_daily = int(stats["max_matches_per_day"])
                        m7, m8 = st.columns(2)
                        m7.metric(
                            "Massimo partite in un giorno",
                            detail_max_daily,
                        )
                        m8.metric(
                            "Budget storico con puntata €20",
                            f"€ {detail_max_daily * 20:.2f}",
                        )

                        detail = selected_df.sort_values(
                            ["date", "time", "id"]
                        ).copy()
                        curve = detail.copy()
                        curve["Profitto cumulato"] = pd.to_numeric(
                            curve["profit"],
                            errors="coerce",
                        ).fillna(0).cumsum()
                        curve["Progressivo"] = range(
                            1,
                            len(curve) + 1,
                        )
                        st.line_chart(
                            curve.set_index("Progressivo")[
                                "Profitto cumulato"
                            ]
                        )

                        with st.expander(
                            "📋 Partite usate nel calcolo",
                            expanded=False,
                        ):
                            detail["Esito"] = detail["outcome"].map(
                                {"V": "🟢 V", "P": "🔴 P"}
                            )
                            detail["Quota"] = pd.to_numeric(
                                detail["current_odds"],
                                errors="coerce",
                            ).round(2)
                            detail["Profitto €"] = pd.to_numeric(
                                detail["profit"],
                                errors="coerce",
                            ).round(2)
                            shown = detail[[
                                "date",
                                "time",
                                "league",
                                "match_name",
                                "Quota",
                                "Esito",
                                "final_score",
                                "Profitto €",
                            ]].rename(columns={
                                "date": "Data",
                                "time": "Ora",
                                "league": "Campionato",
                                "match_name": "Partita",
                                "final_score": "Risultato",
                            })
                            st.dataframe(
                                shown.sort_values(
                                    ["Data", "Ora"],
                                    ascending=[False, False],
                                    na_position="last",
                                ),
                                use_container_width=True,
                                hide_index=True,
                            )

                        pending_now = (
                            df[
                                ~df["outcome"].isin(["V", "P"])
                            ].copy()
                            if not df.empty
                            else pd.DataFrame(columns=ALL_COLUMNS)
                        )
                        selected_pending = apply_generated_strategy_name(
                            pending_now,
                            strategy_name,
                        )

                        with st.expander(
                            f"⏳ Partite attuali compatibili ({len(selected_pending)})",
                            expanded=False,
                        ):
                            if selected_pending.empty:
                                st.info(
                                    "Nessuna partita in attesa rispetta questa strategia."
                                )
                            else:
                                upcoming = selected_pending.copy()
                                upcoming["Quota"] = pd.to_numeric(
                                    upcoming["current_odds"],
                                    errors="coerce",
                                ).round(2)
                                upcoming = upcoming[[
                                    "date",
                                    "time",
                                    "league",
                                    "match_name",
                                    "Quota",
                                ]].rename(columns={
                                    "date": "Data",
                                    "time": "Ora",
                                    "league": "Campionato",
                                    "match_name": "Partita",
                                })
                                st.dataframe(
                                    upcoming.sort_values(
                                        ["Data", "Ora"],
                                        ascending=[False, False],
                                        na_position="last",
                                    ),
                                    use_container_width=True,
                                    hide_index=True,
                                )

                with st.expander(
                    "🔬 Analisi avanzate e verifiche tecniche",
                    expanded=False,
                ):
                    st.caption(
                        "Queste tabelle servono al controllo del motore, non alla "
                        "decisione quotidiana. I loro calcoli restano attivi."
                    )
                    st.write(
                        f"Snapshot storici disponibili: {snapshot_count}"
                    )

                    if not definitive.empty:
                        st.markdown("#### Classifica definitiva completa")
                        definitive_display = add_human_strategy_column(
                            definitive
                        )
                        st.dataframe(
                            definitive_display,
                            use_container_width=True,
                            hide_index=True,
                        )

                    strong_watch = build_strong_watchlist(
                        ranking,
                        history_table,
                        snapshot_count,
                        selections,
                        closed,
                        elite_table,
                    )
                    st.markdown("#### Strategie in osservazione")
                    if strong_watch.empty:
                        st.info(
                            "Nessuna strategia abbastanza consolidata da mostrare."
                        )
                    else:
                        st.dataframe(
                            add_human_strategy_column(strong_watch),
                            use_container_width=True,
                            hide_index=True,
                        )

                    st.markdown("#### Analisi range quote")
                    if odds_table.empty:
                        st.info("Nessun dato disponibile per i range quota.")
                    else:
                        st.dataframe(
                            odds_table,
                            use_container_width=True,
                            hide_index=True,
                        )

                    st.markdown("#### Classifica completa del motore")
                    st.dataframe(
                        ranking.drop(
                            columns=["ID"],
                            errors="ignore",
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )
                    st.caption(follow_message)

        elif ranking is not None:
            st.info(
                "Nessuna strategia supera il campione minimo scelto. "
                "Per testare il funzionamento puoi abbassarlo temporaneamente."
            )

elif page == "💰 Profitto Elite storico":
    st.subheader("💰 Profitto storico della strategia Elite")
    st.caption(
        "Il calcolo usa esclusivamente l'Elite stabile introdotta il "
        "20 agosto 2026 alle 22:52: da quel momento la strategia ufficiale "
        "cambia soltanto dopo 5 conferme consecutive."
    )

    all_matches = get_matches()
    stake_simulation = st.number_input(
        "Puntata simulata per partita (€)",
        min_value=1.0,
        value=20.0,
        step=1.0,
        key="elite_history_stake",
    )
    st.success(
        "✅ Agosto è incluso solo dal 20/08/2026 alle 22:52 in avanti. "
        "Da quel momento viene seguita la prima Elite consolidata e ogni "
        "successivo cambio ufficiale registrato dopo una ricerca."
    )

    timeline, elite_bets, period_summary = simulate_dynamic_elite(
        all_matches,
        stake=float(stake_simulation),
        confirmed_only=True,
    )

    if timeline.empty:
        st.info(
            "Non risultano ancora stati storici della strategia ufficiale. "
            "Apri prima «Trova metodo migliore» per registrare il consiglio."
        )
    else:
        eligible_timeline = timeline[
            timeline["Consolidata"].fillna(False).astype(bool)
            & timeline["Indicazione attiva"].fillna(False).astype(bool)
        ]
        first_advice = (
            eligible_timeline["Dal"].min()
            if not eligible_timeline.empty
            else pd.NaT
        )
        if pd.notna(first_advice):
            st.info(
                "Calcolo avviato dal primo consiglio Elite consolidato e "
                f"attivo: {first_advice.strftime('%d/%m/%Y alle %H:%M')}. "
                "I periodi precedenti o non attivi restano esclusi."
            )
        else:
            st.warning(
                "Nello storico non risulta ancora un periodo contemporaneamente "
                "consolidato e attivo."
            )

        if elite_bets.empty:
            st.warning(
                "Nel periodo storico disponibile non risultano partite "
                "concluse compatibili con i consigli Elite registrati."
            )
        else:
            total_bets = int(len(elite_bets))
            wins = int((elite_bets["outcome"] == "V").sum())
            losses = int((elite_bets["outcome"] == "P").sum())
            staked = total_bets * float(stake_simulation)
            profit = float(
                elite_bets["Profitto simulato €"].sum()
            )
            roi = profit / staked * 100.0 if staked else 0.0
            win_rate = wins / total_bets * 100.0 if total_bets else 0.0
            avg_profit = profit / total_bets if total_bets else 0.0

            daily_counts = (
                elite_bets["_elite_kickoff"]
                .dt.normalize()
                .value_counts()
            )
            max_daily = int(
                daily_counts.max()
                if not daily_counts.empty
                else 0
            )
            strategy_switches = int(
                (
                    timeline["Strategia"].astype(str)
                    != timeline["Strategia"].astype(str).shift()
                ).sum() - 1
            )
            strategy_switches = max(0, strategy_switches)

            a1, a2, a3, a4 = st.columns(4)
            a1.metric("Giocate", total_bets)
            a2.metric("Vinte / Perse", f"{wins} / {losses}")
            a3.metric("Puntato", f"€ {staked:.2f}")
            a4.metric("Profitto Elite", f"€ {profit:.2f}")

            b1, b2, b3, b4 = st.columns(4)
            b1.metric("ROI", f"{roi:.2f}%")
            b2.metric("Win rate", f"{win_rate:.2f}%")
            b3.metric("Utile medio / giocata", f"€ {avg_profit:.2f}")
            b4.metric("Cambi strategia", strategy_switches)

            c1, c2 = st.columns(2)
            c1.metric(
                "Massimo partite in un giorno",
                max_daily,
            )
            c2.metric(
                "Budget massimo storico",
                f"€ {max_daily * float(stake_simulation):.2f}",
            )

            curve = elite_bets.copy().reset_index(drop=True)
            curve["Progressivo"] = range(1, len(curve) + 1)
            curve["Profitto cumulato €"] = (
                curve["Profitto simulato €"].cumsum()
            )
            st.markdown("### 📈 Andamento del profitto Elite")
            st.line_chart(
                curve.set_index("Progressivo")[
                    "Profitto cumulato €"
                ]
            )

            st.markdown("### 📆 Risultato per mese")
            monthly = curve.copy()
            monthly["Mese"] = (
                monthly["_elite_kickoff"]
                .dt.to_period("M")
                .astype(str)
            )
            monthly_table = (
                monthly.groupby("Mese", as_index=False)
                .agg(
                    Giocate=("id", "count"),
                    Vinte=("outcome", lambda s: int((s == "V").sum())),
                    **{"Profitto €": ("Profitto simulato €", "sum")},
                )
            )
            monthly_table["Puntato €"] = (
                monthly_table["Giocate"] * float(stake_simulation)
            )
            monthly_table["ROI %"] = np.where(
                monthly_table["Puntato €"] > 0,
                monthly_table["Profitto €"]
                / monthly_table["Puntato €"] * 100.0,
                0.0,
            )
            for numeric_column in ["Profitto €", "Puntato €", "ROI %"]:
                monthly_table[numeric_column] = pd.to_numeric(
                    monthly_table[numeric_column],
                    errors="coerce",
                ).fillna(0).round(2)
            st.dataframe(
                monthly_table.sort_values("Mese", ascending=False),
                use_container_width=True,
                hide_index=True,
            )

            st.markdown("### 🔄 Periodi e cambi della strategia")
            periods_display = period_summary.copy()
            periods_display["Dal"] = pd.to_datetime(
                periods_display["Dal"],
                errors="coerce",
            ).dt.strftime("%d/%m/%Y %H:%M")
            periods_display["Al"] = pd.to_datetime(
                periods_display["Al"],
                errors="coerce",
            ).dt.strftime("%d/%m/%Y %H:%M")
            periods_display["Strategia"] = periods_display[
                "Strategia"
            ].map(human_strategy_name)
            periods_display["Consolidata"] = periods_display[
                "Consolidata"
            ].map({True: "Sì", False: "No"})
            st.dataframe(
                periods_display[[
                    "Dal", "Al", "Strategia", "Consolidata",
                    "Indicazione", "Giocate", "Vinte",
                    "Puntato €", "Profitto €", "ROI %",
                ]],
                use_container_width=True,
                hide_index=True,
            )

            with st.expander(
                "📋 Tutte le partite della simulazione",
                expanded=False,
            ):
                details = elite_bets.copy()
                details["Data"] = details[
                    "_elite_kickoff"
                ].dt.strftime("%d/%m/%Y %H:%M")
                details["Strategia Elite"] = details[
                    "_elite_strategy"
                ].map(human_strategy_name)
                details["Esito"] = details["outcome"].map({
                    "V": "🟢 V",
                    "P": "🔴 P",
                })
                details["Partita"] = details["match_name"]
                st.dataframe(
                    details[[
                        "Data", "Partita", "Strategia Elite",
                        "Quota simulata", "Esito",
                        "Puntata simulata €", "Profitto simulato €",
                    ]],
                    use_container_width=True,
                    hide_index=True,
                )

        st.caption(
            "Il calcolo segue soltanto i cambi reali del campo «strategia "
            "ufficiale» salvati dopo ogni ricerca. Semafori, challenger e "
            "valutazioni ricostruite a posteriori non modificano i periodi."
        )


elif page == "📥 Importa/Esporta":
    st.subheader("📥 Importa / Esporta")
    uploaded_excel = st.file_uploader("Importa database Excel", type=["xlsx"])
    if uploaded_excel and st.button("Importa Excel"):
        imported = pd.read_excel(uploaded_excel, sheet_name=0)
        rename = {
            "ID":"id","Data":"date","Ora":"time","Campionato":"league","Partita":"match_name",
            "Giornata/Fase":"round_name","Mercato":"market","Esito giocato":"pick",
            "Scelto da Ale":"selected_by_ale","Metodo associato":"associated_method",
            "Prob. IA 1":"prob_1","Prob. IA X":"prob_x","Prob. IA 2":"prob_2",
            "Quota reale":"fair_odds","Quota iniziale":"opening_odds","Quota attuale":"current_odds",
            "C. AFF.":"c_aff","FLBK":"flbk","C. FB.":"c_fb","QRA/QA":"qra_qa","QI/QA":"qi_qa",
            "Colore allibramento":"allibramento_color","Valore allibramento":"allibramento_value",
            "Allibramento medio":"allibramento_avg","ALLB indicatore":"allb","MTR":"mtr","SCL":"scl",
            "CAL":"cal","STATUS":"status","Puntata (€)":"stake","Quota giocata":"played_odds",
            "Esito finale (V/P)":"outcome","Risultato finale":"final_score",
            "Ritorno lordo (€)":"gross_return","Profitto netto (€)":"profit",
            "1X2 presente":"flag_1x2","Over 1.5":"flag_over_15","Over 2.5":"flag_over_25",
            "Under 2.5":"flag_under_25","Under 3.5":"flag_under_35",
            "Multigol 1-3":"flag_multigol_13","Multigol 1-4":"flag_multigol_14",
            "Formula 4":"flag_formula4","Easy Over":"flag_easy_over","Super Over":"flag_super_over"
        }
        imported = imported.rename(columns=rename)
        count = 0
        existing = set(get_matches()["id"].astype(str)) if not get_matches().empty else set()
        for _,row in imported.iterrows():
            record = blank_match()
            for col in ALL_COLUMNS:
                if col in imported.columns:
                    record[col] = row.get(col)
            record["id"] = str(record["id"]).zfill(4)
            for col in METHOD_COLUMNS.values():
                value = record.get(col)
                record[col] = 1 if str(value).upper() in ["1","SI","TRUE"] else 0
            if record["id"] not in existing:
                save_record(record); count += 1
        st.success(f"Importate {count} partite nuove.")
    df = get_matches()
    csv = df.to_csv(index=False).encode("utf-8-sig")
    st.download_button("Scarica CSV",csv,"strategy-bet.csv","text/csv")
    out = io.BytesIO()
    with pd.ExcelWriter(out,engine="openpyxl") as writer:
        df.to_excel(writer,index=False,sheet_name="Database")
        pd.DataFrame([summary(df)]).to_excel(writer,index=False,sheet_name="Statistiche")
    st.download_button("Scarica Excel",out.getvalue(),"strategy-bet.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

elif page == "⚙️ Configurazione":
    st.subheader("⚙️ Configurazione")
    st.write("Archivio attuale:", storage_label())
    st.markdown("""
**Per la lettura automatica** aggiungi nelle Secrets:
```toml
OPENAI_API_KEY="..."
OPENAI_MODEL="gpt-4.1-mini"
```

**Per salvare i dati in modo permanente** crea la tabella Supabase usando `supabase_schema.sql`, poi aggiungi:
```toml
SUPABASE_URL="..."
SUPABASE_KEY="..."
```
""")
    if not use_supabase():
        st.warning("Su Streamlit Cloud il database SQLite locale può essere perso dopo riavvii o aggiornamenti. Configura Supabase prima di inserire dati importanti.")

