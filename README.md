# Wayback 推特视频存档检测器

一个 Windows 小工具：粘贴 Wayback Machine 存档的 Twitter/X 页面链接，自动判断里面的视频是不是真的被存档了，能下就一键下载。

## 怎么用

1. 双击 `WaybackVideo.exe`。
2. 把 Wayback 存档页链接粘进输入框，一行一条，例如：
   `https://web.archive.org/web/20240101000000/https://twitter.com/user/status/1234567890`
3. 点「① 检测链接」：
   - ✅ **可下载**：页面里的 `video.twimg.com` 视频文件确实被 Wayback 存了；
   - ⚠️ **未存档（空壳）**：存档页里能找到视频地址，但视频文件本身没被存，下不了；
   - ⚠️ **无视频**：页面里没有视频代码，可能只有图片/文字；
   - ❌ **失败**：页面打不开或没有这个快照。
4. 点「② 下载可下载的视频」，文件存到 exe 同目录的 `output` 文件夹。

## 说明

- 只认 Wayback 存档页链接（`web.archive.org/web/...`），不支持原推链接（原推可能已删/隐藏）。
- 网络默认自动：读系统代理 / Clash 常见端口（7890、7897、10809 等），也可切「直连」或手动填代理。
- Wayback 在国内可能需要开代理才能连上。
- 支持 mp4 和 m3u8（HLS）：m3u8 会逐个下载存档的片段，用内置 ffmpeg 合成 mp4；如果片段没被存档或合成失败，会尝试合并为 `.ts`（VLC、PotPlayer 等可播放）。
- 未签名的 exe 首次运行 Windows 可能弹 SmartScreen，点「更多信息 → 仍要运行」。

## 从源码运行 / 重新打包

```bat
pip install -r requirements.txt pyinstaller
python app.py
pyinstaller --noconfirm --onefile --windowed --name WaybackVideo app.py
```