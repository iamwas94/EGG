import io
import json
import os
import time
from pathlib import Path

import jwt
import pandas as pd
import requests

STATE_PATH = Path("state.json")
HISTORY_PATH = Path("data/fred_history.json")
SERIES = ["PCEPILFE", "FEDFUNDS", "STLFSI4", "T10Y2Y"]
DEFAULT_REPORT_URL = "https://iamwas94.github.io/EGG/"


def fetch_series(sid: str) -> pd.DataFrame:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
    df = pd.read_csv(io.StringIO(requests.get(url, timeout=20).text), na_values=".")
    df = df.rename(columns={df.columns[0]: "date", sid: "val"})
    df["date"] = pd.to_datetime(df["date"])
    df["val"] = pd.to_numeric(df["val"], errors="coerce")
    return df.dropna(subset=["val"]).sort_values("date").reset_index(drop=True)


def add_fedfunds_available_date(df: pd.DataFrame, extra_lag_days: int = 0) -> pd.DataFrame:
    out = df.copy()
    out["available_date"] = out["date"].apply(
        lambda d: (
            d + pd.DateOffset(months=1) + pd.offsets.BDay(0) + pd.Timedelta(days=extra_lag_days)
        ).normalize()
    )
    return out


def analyze_fedfunds_as_of(
    df: pd.DataFrame, as_of_date=None, threshold: float = 0.10, extra_lag_days: int = 0
) -> dict:
    work = add_fedfunds_available_date(df, extra_lag_days=extra_lag_days)
    if as_of_date is not None:
        as_of_ts = pd.Timestamp(as_of_date).normalize()
        hist = work[work["available_date"] <= as_of_ts].reset_index(drop=True)
    else:
        hist = work.reset_index(drop=True)

    if hist.empty:
        return {"val": None, "obs_date": None, "available_date": None, "trend": "보합", "turns": []}

    vals = hist["val"].to_numpy(dtype=float)
    obs_dates = hist["date"].to_numpy()
    avail_dates = hist["available_date"].to_numpy()

    trend = None
    run_high_idx, run_high_val = 0, vals[0]
    run_low_idx, run_low_val = 0, vals[0]
    turns = []

    for i in range(len(vals)):
        v = vals[i]
        if trend is None:
            if v > run_high_val:
                run_high_idx, run_high_val = i, v
            if v < run_low_val:
                run_low_idx, run_low_val = i, v

            if v - run_low_val >= threshold:
                trend = "UP"
                turns.append(
                    {
                        "type": "UP",
                        "from_obs_date": pd.Timestamp(obs_dates[run_low_idx]).strftime("%Y-%m-%d"),
                        "to_obs_date": pd.Timestamp(obs_dates[i]).strftime("%Y-%m-%d"),
                        "from_val": float(run_low_val),
                        "to_val": float(v),
                    }
                )
                run_high_idx, run_high_val = i, v
            elif run_high_val - v >= threshold:
                trend = "DOWN"
                turns.append(
                    {
                        "type": "DOWN",
                        "from_obs_date": pd.Timestamp(obs_dates[run_high_idx]).strftime("%Y-%m-%d"),
                        "to_obs_date": pd.Timestamp(obs_dates[i]).strftime("%Y-%m-%d"),
                        "from_val": float(run_high_val),
                        "to_val": float(v),
                    }
                )
                run_low_idx, run_low_val = i, v
        elif trend == "UP":
            if v > run_high_val:
                run_high_idx, run_high_val = i, v
            elif run_high_val - v >= threshold:
                trend = "DOWN"
                turns.append(
                    {
                        "type": "DOWN",
                        "from_obs_date": pd.Timestamp(obs_dates[run_high_idx]).strftime("%Y-%m-%d"),
                        "to_obs_date": pd.Timestamp(obs_dates[i]).strftime("%Y-%m-%d"),
                        "from_val": float(run_high_val),
                        "to_val": float(v),
                    }
                )
                run_low_idx, run_low_val = i, v
        elif trend == "DOWN":
            if v < run_low_val:
                run_low_idx, run_low_val = i, v
            elif v - run_low_val >= threshold:
                trend = "UP"
                turns.append(
                    {
                        "type": "UP",
                        "from_obs_date": pd.Timestamp(obs_dates[run_low_idx]).strftime("%Y-%m-%d"),
                        "to_obs_date": pd.Timestamp(obs_dates[i]).strftime("%Y-%m-%d"),
                        "from_val": float(run_low_val),
                        "to_val": float(v),
                    }
                )
                run_high_idx, run_high_val = i, v

    trend_kr = "상승" if trend == "UP" else ("하락" if trend == "DOWN" else "보합")
    return {
        "val": float(vals[-1]),
        "obs_date": pd.Timestamp(obs_dates[-1]).strftime("%Y-%m-%d"),
        "available_date": pd.Timestamp(avail_dates[-1]).strftime("%Y-%m-%d"),
        "trend": trend_kr,
        "turns": turns,
    }


def t10y2y_trend(df: pd.DataFrame, min_break: float = 0.0) -> str:
    prev_dir, swing_high, swing_low, trend = 0, None, None, None
    vals = df["val"].to_numpy()
    for i in range(1, len(vals)):
        diff = vals[i] - vals[i - 1]
        if swing_high is not None and vals[i] > swing_high + min_break:
            trend, swing_high = "UP", None
        if swing_low is not None and vals[i] < swing_low - min_break:
            trend, swing_low = "DOWN", None
        if diff > 0:
            if prev_dir == -1:
                swing_low = vals[i - 1]
            prev_dir = 1
        elif diff < 0:
            if prev_dir == 1:
                swing_high = vals[i - 1]
            prev_dir = -1
    return "상승" if trend == "UP" else "하락"


def save_history(dfs: dict[str, pd.DataFrame]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "series": {}}
    for sid, df in dfs.items():
        if sid == "PCEPILFE":
            limit = 60
        elif sid == "FEDFUNDS":
            limit = 120
        else:
            limit = 400

        work = add_fedfunds_available_date(df) if sid == "FEDFUNDS" else df
        sub = work.tail(limit)
        rows = []
        for _, row in sub.iterrows():
            item = {"date": row["date"].strftime("%Y-%m-%d"), "val": float(row["val"])}
            if sid == "FEDFUNDS":
                item["available_date"] = row["available_date"].strftime("%Y-%m-%d")
            rows.append(item)
        payload["series"][sid] = rows
    HISTORY_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def get_works_token() -> str:
    raw_key = os.environ["WORKS_PRIVATE_KEY"].strip()
    if "\\n" in raw_key:
        raw_key = raw_key.replace("\\n", "\n")

    now = int(time.time())
    assertion = jwt.encode(
        {
            "iss": os.environ["WORKS_CLIENT_ID"].strip(),
            "sub": os.environ["WORKS_SERVICE_ACCOUNT"].strip(),
            "iat": now,
            "exp": now + 3600,
        },
        raw_key,
        algorithm="RS256",
    )
    res = requests.post(
        "https://auth.worksmobile.com/oauth2/v2.0/token",
        data={
            "assertion": assertion,
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "client_id": os.environ["WORKS_CLIENT_ID"].strip(),
            "client_secret": os.environ["WORKS_CLIENT_SECRET"].strip(),
            "scope": "bot",
        },
        timeout=15,
    )
    if not res.ok:
        print("Token API error:", res.status_code, res.text)
        res.raise_for_status()
    return res.json()["access_token"]


def send_works_message(token: str, text: str) -> None:
    bot_id = os.environ["WORKS_BOT_ID"].strip()
    user_id = os.environ["WORKS_USER_ID"].strip()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    direct_url = f"https://www.worksapis.com/v1.0/bots/{bot_id}/users/{user_id}/messages"
    res = requests.post(
        direct_url,
        headers=headers,
        json={"content": {"type": "text", "text": text}},
        timeout=15,
    )
    if res.ok:
        print("Direct message sent:", res.status_code)
        return

    print("Direct API error:", res.status_code, res.text)

    ch = requests.post(
        f"https://www.worksapis.com/v1.0/bots/{bot_id}/channels",
        headers=headers,
        json={"members": [user_id]},
        timeout=15,
    )
    ch.raise_for_status()

    ch_data = ch.json()
    channel_id = ch_data.get("channelId") or ch_data.get("channel_id")
    if not channel_id:
        raise RuntimeError(f"Channel ID missing in response: {ch_data}")

    msg_res = requests.post(
        f"https://www.worksapis.com/v1.0/bots/{bot_id}/channels/{channel_id}/messages",
        headers=headers,
        json={"content": {"type": "text", "text": text}},
        timeout=15,
    )
    msg_res.raise_for_status()


def main() -> None:
    prev_state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
    dfs, snap, dates = {}, {}, {}

    for sid in SERIES:
        df = fetch_series(sid)
        dfs[sid] = df
        if sid == "FEDFUNDS":
            ff = analyze_fedfunds_as_of(df, as_of_date=None, threshold=0.10)
            dates[sid] = ff["obs_date"]
            snap[sid] = f"{ff['val']:.2f}% ({ff['trend']})"
        else:
            dates[sid] = df["date"].iloc[-1].strftime("%Y-%m-%d")
            if sid == "T10Y2Y":
                snap[sid] = t10y2y_trend(df)
            elif sid == "PCEPILFE":
                yoy = (df["val"].iloc[-1] / df["val"].iloc[-13] - 1) * 100 if len(df) >= 13 else df["val"].iloc[-1]
                prev_yoy = (df["val"].iloc[-2] / df["val"].iloc[-14] - 1) * 100 if len(df) >= 14 else yoy
                snap[sid] = f"{yoy:.2f}% ({'상승' if yoy >= prev_yoy else '하락'})"
            else:
                cur, prv = df["val"].iloc[-1], df["val"].iloc[-2]
                tr = "상승" if cur >= prv else "하락"
                snap[sid] = f"{cur:+.2f} ({tr})"

    save_history(dfs)

    stress_down = "하락" in snap["STLFSI4"]
    spread_up = snap["T10Y2Y"] == "상승"
    badge = "롱 매수" if (stress_down != spread_up) else "숏 매수"

    cur_state = {"dates": dates, "snap": snap, "badge": badge}
    if cur_state == prev_state:
        print("변경 없음")
        return

    STATE_PATH.write_text(json.dumps(cur_state, ensure_ascii=False, indent=2), encoding="utf-8")
    report_url = os.environ.get("REPORT_URL", DEFAULT_REPORT_URL).strip() or DEFAULT_REPORT_URL
    msg = (
        f"[FRED 매크로 업데이트] 시그널: {badge}\n"
        f"- PCEPILFE: {snap['PCEPILFE']} ({dates['PCEPILFE']})\n"
        f"- FEDFUNDS: {snap['FEDFUNDS']} ({dates['FEDFUNDS']})\n"
        f"- STLFSI4: {snap['STLFSI4']} ({dates['STLFSI4']})\n"
        f"- T10Y2Y: {snap['T10Y2Y']} ({dates['T10Y2Y']})\n"
        f"- 보고서: {report_url}"
    )
    send_works_message(get_works_token(), msg)


if __name__ == "__main__":
    main()
