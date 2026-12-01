#!/usr/bin/env python3
"""v3 TTS: Faster, punchier paragraph-level MiniMax t2a_v2 (speed 1.12-1.17),
natural prosody (no forced calm), crisp 0.16s paragraph gaps, 985 -> 九八五."""
import json
import pathlib
import time
import urllib.request
import wave

WORK_DIR = pathlib.Path("/Users/eason/dsh_cache/pipeline/assemble/v3")
PRESET_PATH = pathlib.Path("/Users/eason/dsh_cache/scripts/voice_preset.json")
MINIMAX_ENV = pathlib.Path.home() / ".config/minimax/.env"

PARA_GAP_SEC = 0.16

PARAGRAPHS = [
    {
        "para_id": "para_01",
        "seg_ids": ["seg_01", "seg_02", "seg_03"],
        "speed": 1.15,
        "tts_text": (
            "双非想保研进九八五，很多时候卡住你的，不是第一学历，<#0.14#>而是信息差！"
            "我是从双非机械保研到北航的，读研期间又拿了五段大厂实习。"
            "其实回头看，只要提前看懂下面这三件事，普通本科一样有机会。"
        ),
    },
    {
        "para_id": "para_02",
        "seg_ids": ["seg_04", "seg_05", "seg_06"],
        "speed": 1.17,
        "tts_text": (
            "第一件事，选对学院，<#0.12#>很多时候比你在本专业死磕还要关键。"
            "很多人学机械就只报机械学院，其实不少工科名校，都是各院系独立招生的！"
            "像机械电子这类工科，在北航能投十个左右学院，有些冷门院系门槛低，出路并不差。"
        ),
    },
    {
        "para_id": "para_03",
        "seg_ids": ["seg_07", "seg_08", "seg_09"],
        "speed": 1.14,
        "tts_text": (
            "第二件事，大学时间有限，别把精力全耗在长周期的竞赛上。"
            "准备一场比赛动辄两三个月，但是保研复试时，<#0.12#>导师更看重你的科研经历和论文！"
            "在稳住绩点排名和英语六级的前提下，尽早进组出科研成果，性价比高很多。"
        ),
    },
    {
        "para_id": "para_04",
        "seg_ids": ["seg_10", "seg_11", "seg_12"],
        "speed": 1.17,
        "tts_text": (
            "第三件事，选学校和专业时，把城市和地域资源排在前面。"
            "我当年也拿过其他九八五的录取，还是选了北京，就是因为周边大厂和实习机会密集！"
            "我研究生能刷出五段实习，很大程度上就是学校离产业近，课余就能去面试。"
        ),
    },
    {
        "para_id": "para_05",
        "seg_ids": ["seg_13", "seg_14"],
        "speed": 1.12,
        "tts_text": (
            "保研拼的从来不只是埋头苦学，更考验你提前看清规则和选择的能力。<#0.16#>"
            "如果你也在准备保研或大学规划，点击左下角关注并预约直播，我在直播间把细节讲给你听。"
        ),
    },
]


def load_env(path: pathlib.Path) -> dict:
    d = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip().strip("\"'")
    return d


def main():
    t0 = time.perf_counter()
    env = load_env(MINIMAX_ENV)
    api_key = env["MINIMAX_API_KEY"]
    preset = json.loads(PRESET_PATH.read_text(encoding="utf-8"))

    segs_dir = WORK_DIR / "tts_paras"
    segs_dir.mkdir(parents=True, exist_ok=True)

    records = []
    total_chars = 0

    for idx, p in enumerate(PARAGRAPHS):
        pid = p["para_id"]
        out_wav = segs_dir / f"{pid}.wav"
        vs = {
            "voice_id": preset["voice_id"],
            "speed": p["speed"],
            "vol": preset["vol"],
            "pitch": preset["pitch"],
        }
        if preset.get("emotion"):
            vs["emotion"] = preset["emotion"]

        payload = {
            "model": preset["model"],
            "text": p["tts_text"],
            "stream": False,
            "language_boost": preset["language_boost"],
            "voice_setting": vs,
            "audio_setting": preset["audio_setting"],
            "output_format": "hex",
        }
        req = urllib.request.Request(
            "https://api.minimaxi.com/v1/t2a_v2",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode("utf-8"))

        br = res.get("base_resp", {})
        if br.get("status_code") != 0:
            raise RuntimeError(f"MiniMax error at {pid}: {br}")

        out_wav.write_bytes(bytes.fromhex(res["data"]["audio"]))
        extra = res.get("extra_info", {})
        chars = int(extra.get("usage_characters", len(p["tts_text"])))
        total_chars += chars

        with wave.open(str(out_wav), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            rate = wf.getframerate()
            nf = wf.getnframes()
            dur = nf / float(rate)

        print(f"[{idx+1}/{len(PARAGRAPHS)}] {pid} (speed={p['speed']}): dur={dur:.3f}s chars={chars}")
        records.append({
            "para_id": pid,
            "seg_ids": p["seg_ids"],
            "speed": p["speed"],
            "tts_text": p["tts_text"],
            "wav": str(out_wav),
            "duration": dur,
            "nframes": nf,
            "framerate": rate,
            "nchannels": ch,
            "sampwidth": sw,
            "usage_characters": chars,
        })

    ref_rate = records[0]["framerate"]
    ref_ch = records[0]["nchannels"]
    ref_sw = records[0]["sampwidth"]
    gap_frames = int(round(PARA_GAP_SEC * ref_rate))
    gap_bytes = b"\x00" * (gap_frames * ref_ch * ref_sw)

    voice_wav = WORK_DIR / "voice.wav"
    cur_frame = 0
    para_timeline = []

    with wave.open(str(voice_wav), "wb") as owf:
        owf.setnchannels(ref_ch)
        owf.setsampwidth(ref_sw)
        owf.setframerate(ref_rate)
        for i, rec in enumerate(records):
            with wave.open(rec["wav"], "rb") as iwf:
                data = iwf.readframes(iwf.getnframes())
            st = cur_frame / float(ref_rate)
            owf.writeframes(data)
            cur_frame += rec["nframes"]
            en = cur_frame / float(ref_rate)
            para_timeline.append({
                "para_id": rec["para_id"],
                "seg_ids": rec["seg_ids"],
                "speed": rec["speed"],
                "start": round(st, 4),
                "end": round(en, 4),
                "duration": round(en - st, 4),
                "usage_characters": rec["usage_characters"],
            })
            if i < len(records) - 1:
                owf.writeframes(gap_bytes)
                cur_frame += gap_frames

    total_dur = cur_frame / float(ref_rate)
    elapsed = time.perf_counter() - t0
    meta = {
        "voice_wav": str(voice_wav),
        "total_duration": round(total_dur, 4),
        "para_gap_sec": PARA_GAP_SEC,
        "total_usage_characters": total_chars,
        "elapsed_sec": round(elapsed, 2),
        "paragraphs": para_timeline,
    }
    (WORK_DIR / "voice_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Done: voice.wav total_duration={total_dur:.3f}s total_chars={total_chars} elapsed={elapsed:.2f}s")


if __name__ == "__main__":
    main()
