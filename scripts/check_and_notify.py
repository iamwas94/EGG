import io
import json
import os
import time
from pathlib import Path

import jwt
import pandas as pd
import requests

STATE_PATH = Path("state.json")
SERIES = ["PCEPILFE", "FEDFUNDS", "STLFSI4", "T10Y2Y"]


def fetch_series(sid: str) -> pd.DataFrame:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}"
    df = pd.read_csv(io.StringIO(requests.get(url, timeout=20).text), na_values=".")
    df = df.rename(columns={df.columns[0]: "date", sid: "val"})
    df["date"] = pd.to_datetime(df["date"])
    df["val"] = pd.to_numeric(df["val"], errors="coerce")
    return df.dropna(subset=["val"]).sort_values("date").reset_index(drop=True)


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

    info = requests.get(
        f"https://www.worksapis.com/v1.0/bots/{bot_id}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
    )
    print("Bot info:", info.status_code, info.text)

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

    # 채널 생성 (members 필드 사용)
    ch = requests.post(
        f"https://www.worksapis.com/v1.0/bots/{bot_id}/channels",
        headers=headers,
        json={"members": [user_id]},
        timeout=15,
    )
    print("Channel:", ch.status_code, ch.text)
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
    print("Channel msg:", msg_res.status_code, msg_res.text)
    msg_res.raise_for_status()


def main() -> None:
    prev_state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
    snap, dates = {}, {}

    for sid in SERIES:
        df = fetch_series(sid)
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
            snap[sid] = f"{cur:.2f}% ({tr})" if sid == "FEDFUNDS" else f"{cur:+.2f} ({tr})"

    stress_down = "하락" in snap["STLFSI4"]
    spread_up = snap["T10Y2Y"] == "상승"
    badge = "롱 매수" if (stress_down != spread_up) else "숏 매수"

    cur_state = {"dates": dates, "snap": snap, "badge": badge}
    if cur_state == prev_state:
        print("변경 없음")
        return

    STATE_PATH.write_text(json.dumps(cur_state, ensure_ascii=False, indent=2), encoding="utf-8")
    msg = (
        f"[FRED 매크로 업데이트] 시그널: {badge}\n"
        f"- PCEPILFE: {snap['PCEPILFE']} ({dates['PCEPILFE']})\n"
        f"- FEDFUNDS: {snap['FEDFUNDS']} ({dates['FEDFUNDS']})\n"
        f"- STLFSI4: {snap['STLFSI4']} ({dates['STLFSI4']})\n"
        f"- T10Y2Y: {snap['T10Y2Y']} ({dates['T10Y2Y']})"
    )
    send_works_message(get_works_token(), msg)


if __name__ == "__main__":
    main()
