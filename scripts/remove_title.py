"""去掉直播底片顶部烧录的黄色标题（不重绘人物）。
流程：
1. 取视频 40 帧时间中值 → 得到干净静态画面
2. 黄色文字 + 黑描边 → 精细遮罩
3. 顶部 600px 条带交给 RunningHub Seedream 5.5 去字补墙纸（仅此一张图）
4. ECC 对齐 + 颜色匹配回原画面
5. 逐帧只替换遮罩内像素（羽化 + 加噪点），人物与其余画面保持原片
用法: python remove_title.py in.mp4 out.mp4
依赖: ~/.config/runninghub/.env 中的 RUNNINGHUB_API_KEY；opencv、numpy
"""
import sys, os, json, time, subprocess, urllib.request
import numpy as np, cv2

APP = "2120406838423412738"  # Seedream-v5.5-全能图像编辑
PROMPT = ("只去掉图1中间两行黄色的文字（包括文字的黑色描边），被文字挡住的地方用周围一模一样的墙面纹理和背景内容自然补全。"
          "除了去掉文字，画面其他任何部分都不要改变，所有物体的位置、大小、颜色、花纹、底部的头发都保持和原图像素级一致。不要添加任何东西。")
BAND = 600


def key():
    for line in open(os.path.expanduser("~/.config/runninghub/.env")):
        if "RUNNINGHUB_API_KEY" in line:
            return line.split("=", 1)[1].strip().strip("'\"")


def rh(path, body):
    req = urllib.request.Request("https://www.runninghub.cn" + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def seedream_clean(band_png, out_png):
    k = key()
    up = subprocess.run(["curl", "-s", "-X", "POST", "https://www.runninghub.cn/task/openapi/upload", "-F", f"apiKey={k}",
                         "-F", "fileType=image", "-F", f"file=@{band_png}"], capture_output=True, text=True).stdout
    name = json.loads(up)["data"]["fileName"]
    h, w = cv2.imread(band_png).shape[:2]
    nodes = [{"nodeId": "2", "fieldName": "image", "fieldValue": name}, {"nodeId": "3", "fieldName": "image", "fieldValue": name},
             {"nodeId": "14", "fieldName": "text", "fieldValue": PROMPT},
             {"nodeId": "1", "fieldName": "width", "fieldValue": str(w * 2)}, {"nodeId": "1", "fieldName": "height", "fieldValue": str(h * 2)},
             {"nodeId": "1", "fieldName": "resolution", "fieldValue": "2K"}, {"nodeId": "1", "fieldName": "outputFormat", "fieldValue": "png"}]
    tid = rh("/task/openapi/ai-app/run", {"webappId": APP, "apiKey": k, "nodeInfoList": nodes})["data"]["taskId"]
    while True:
        s = rh("/task/openapi/status", {"apiKey": k, "taskId": tid})["data"]
        if s not in ("RUNNING", "QUEUED"): break
        time.sleep(8)
    out = rh("/task/openapi/outputs", {"apiKey": k, "taskId": tid})["data"]
    if not isinstance(out, list): raise RuntimeError(f"Seedream 失败: {str(out)[:300]}")
    urllib.request.urlretrieve(out[0]["fileUrl"], out_png)


def main(src, dst):
    work = dst + "_work"; os.makedirs(work, exist_ok=True)
    cap = cv2.VideoCapture(src); n = int(cap.get(7)); fps = cap.get(5); W = int(cap.get(3)); H = int(cap.get(4))
    fr = []
    for i in np.linspace(0, n - 1, 40).astype(int):
        cap.set(1, i); ok, f = cap.read()
        if ok: fr.append(f)
    med = np.median(np.stack(fr), 0).astype(np.uint8)

    hsv = cv2.cvtColor(med, cv2.COLOR_BGR2HSV)
    yel = ((hsv[..., 0] > 15) & (hsv[..., 0] < 42) & (hsv[..., 1] > 90) & (hsv[..., 2] > 130)).astype(np.uint8) * 255
    yel[:150] = 0; yel[480:] = 0
    dark = ((hsv[..., 2] < 90) & (cv2.dilate(yel, np.ones((13, 13), np.uint8)) > 0)).astype(np.uint8) * 255
    mask = cv2.dilate(cv2.bitwise_or(yel, dark), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    band = med[:BAND]; cv2.imwrite(f"{work}/band.png", band)
    if not os.path.exists(f"{work}/band_clean.png"):
        seedream_clean(f"{work}/band.png", f"{work}/band_clean.png")
    sd = cv2.resize(cv2.imread(f"{work}/band_clean.png"), (W, BAND), interpolation=cv2.INTER_AREA)

    valid = (cv2.dilate(mask[:BAND], np.ones((25, 25), np.uint8)) == 0).astype(np.uint8); valid[540:] = 0
    g1 = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY).astype(np.float32); g2 = cv2.cvtColor(sd, cv2.COLOR_BGR2GRAY).astype(np.float32)
    warp = np.eye(2, 3, dtype=np.float32)
    cc, warp = cv2.findTransformECC(g1, g2, warp, cv2.MOTION_AFFINE, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6), valid, 5)
    sd = cv2.warpAffine(sd, warp, (W, BAND), flags=cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REFLECT).astype(np.float32)
    for c in range(3):
        a = sd[..., c][valid > 0]; b = band[..., c][valid > 0].astype(np.float32)
        sd[..., c] = (sd[..., c] - a.mean()) * (b.std() / a.std()) + b.mean()
    err = float(np.abs(sd - band)[valid > 0].mean())
    print(f"对齐 ECC={cc:.4f} 非字区误差={err:.2f}")
    plate = med.astype(np.float32); plate[:BAND] = sd

    m2 = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17)))
    alpha = (cv2.GaussianBlur(m2, (0, 0), 4).astype(np.float32) / 255)[..., None]
    rows = slice(100, 540); a = alpha[rows]; p = plate[rows]
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(fps), "-i", "-",
                            "-i", src, "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-b:a", "192k", "-shortest", dst], stdin=subprocess.PIPE)
    rng = np.random.default_rng(0); cap.set(1, 0)
    while True:
        ok, f = cap.read()
        if not ok: break
        seg = f[rows].astype(np.float32)
        f[rows] = np.clip(seg * (1 - a) + (p + rng.normal(0, 1.6, seg.shape)) * a, 0, 255).astype(np.uint8)
        enc.stdin.write(f.tobytes())
    enc.stdin.close(); enc.wait()
    cv2.imwrite(f"{work}/mask.png", mask)
    print("done", dst)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
