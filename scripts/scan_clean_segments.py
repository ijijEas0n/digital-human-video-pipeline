"""扫描直播原片，找适合做数字人底片的干净片段。
逐帧(5fps)检测：人脸是否在、头部偏转、手是否入画/靠近脸、画面亮度；
结合字幕时间轴算说话覆盖率，滑窗打分，输出候选片段 JSON。
用法: .venv/bin/python scripts/scan_clean_segments.py <video> <normalized.json> <out_dir>
"""
import json, sys, os
import cv2, numpy as np
import mediapipe as mp

video, subs_path, out_dir = sys.argv[1:4]
os.makedirs(out_dir, exist_ok=True)
FPS_S = 5

cap = cv2.VideoCapture(video)
src_fps = cap.get(cv2.CAP_PROP_FPS)
n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
step = max(1, round(src_fps / FPS_S))

mesh = mp.solutions.face_mesh.FaceMesh(static_image_mode=False, max_num_faces=1, refine_landmarks=False)
hands = mp.solutions.hands.Hands(static_image_mode=False, max_num_hands=2, min_detection_confidence=0.5)

rows = []
i = 0
while True:
    ok = cap.grab()
    if not ok:
        break
    if i % step == 0:
        ok, fr = cap.retrieve()
        if not ok:
            break
        small = cv2.resize(fr, (360, int(360 * fr.shape[0] / fr.shape[1])))
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        r = {"t": i / src_fps, "face": 0, "yaw": 9, "pitch": 9, "hand": 0, "hand_near": 0,
             "bright": float(rgb.mean()), "mouth": 0.0, "fx": 0, "fy": 0, "fw": 0}
        fm = mesh.process(rgb)
        if fm.multi_face_landmarks:
            lm = fm.multi_face_landmarks[0].landmark
            xs = np.array([p.x for p in lm]); ys = np.array([p.y for p in lm])
            x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
            fw_ = x1 - x0
            # 简易偏转：鼻尖相对两侧脸颊的位置
            nose, lc, rc = lm[1], lm[234], lm[454]
            yaw = ((nose.x - lc.x) / max(1e-6, rc.x - lc.x) - 0.5) * 2
            top, chin = lm[10], lm[152]
            pitch = ((nose.y - top.y) / max(1e-6, chin.y - top.y) - 0.55) * 2
            mouth = abs(lm[13].y - lm[14].y) / max(1e-6, chin.y - top.y)
            r.update(face=1, yaw=float(yaw), pitch=float(pitch), mouth=float(mouth),
                     fx=float((x0 + x1) / 2), fy=float((y0 + y1) / 2), fw=float(fw_))
        hd = hands.process(rgb)
        if hd.multi_hand_landmarks:
            r["hand"] = 1
            if r["face"]:
                ex0, ex1 = r["fx"] - r["fw"] * 0.9, r["fx"] + r["fw"] * 0.9
                ey0, ey1 = r["fy"] - r["fw"] * 0.9, r["fy"] + r["fw"] * 1.1
                for hl in hd.multi_hand_landmarks:
                    if any(ex0 < p.x < ex1 and ey0 < p.y < ey1 for p in hl.landmark):
                        r["hand_near"] = 1
        rows.append(r)
        if len(rows) % 1500 == 0:
            print(f"{r['t']:.0f}s / {n/src_fps:.0f}s", flush=True)
    i += 1

json.dump(rows, open(f"{out_dir}/frames.json", "w"))

# 字幕说话覆盖
subs = json.load(open(subs_path))
dur = n / src_fps
speech = np.zeros(int(dur * FPS_S) + 10)
for s in subs.values():
    a, b = int(s["start_time"] / 1000 * FPS_S), int(s["end_time"] / 1000 * FPS_S)
    speech[a:b] = 1

T = np.array([r["t"] for r in rows])
face = np.array([r["face"] for r in rows])
yaw = np.abs([r["yaw"] for r in rows]); pitch = np.abs([r["pitch"] for r in rows])
hand = np.array([r["hand"] for r in rows]); near = np.array([r["hand_near"] for r in rows])
mouth = np.array([r["mouth"] for r in rows]); fx = np.array([r["fx"] for r in rows])
fw = np.array([r["fw"] for r in rows])
sp = speech[(T * FPS_S).astype(int)]

good = (face == 1) & (yaw < 0.35) & (pitch < 0.4) & (hand == 0)
cands = []
for L in (20, 15, 10):
    W = L * FPS_S
    for s in range(0, len(rows) - W, FPS_S):
        sl = slice(s, s + W)
        if good[sl].mean() < 0.98 or near[sl].any():
            continue
        jitter = float(np.std(fx[sl]) + np.std(fw[sl]))
        score = good[sl].mean() * 2 + sp[sl].mean() - jitter * 10 - yaw[sl].mean()
        cands.append({"start": float(T[s]), "dur": L, "score": float(score),
                      "speech": float(sp[sl].mean()), "yaw": float(yaw[sl].mean()),
                      "jitter": jitter, "mouth_var": float(np.std(mouth[sl]))})
cands.sort(key=lambda c: -c["score"])
picked = []
for c in cands:
    if all(c["start"] + c["dur"] < p["start"] - 5 or c["start"] > p["start"] + p["dur"] + 5 for p in picked):
        picked.append(c)
    if len(picked) >= 12:
        break
json.dump(picked, open(f"{out_dir}/candidates.json", "w"), ensure_ascii=False, indent=1)
print("good ratio", good.mean(), "hand ratio", hand.mean(), "cands", len(cands))
for p in picked:
    print(p)
