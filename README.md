# Wayback 推特视频/照片存档检测器

一个 Windows 小工具：粘贴 Wayback Machine 存档的 Twitter/X 推文页面链接，自动判断里面的视频、推文照片是不是真的被存档了，能下就一键下载。

## 怎么用

1. 双击 `WaybackVideo.exe`。
2. 把 Twitter/X 原推链接、Wayback 日历页链接或 Wayback 存档页链接粘进输入框，一行一条，例如：
   - `https://twitter.com/用户名/status/1234567890`
   - `https://web.archive.org/web/2021*/https://twitter.com/用户名/status/1234567890`
3. 点「① 检测链接」：
   - 工具会先通过 Wayback CDX 解析这条页面**全部存档时间**，再按顶部「存档时间」下拉框统一处理，不再逐个弹窗点选；
   - 下拉框三选一：`保留最新`（默认，只取最新的 HTTP 200 快照）、`保留最旧`（只取最旧的 HTTP 200 快照）、`全部保留`（所有 HTTP 200 快照都检测）；
   - 按策略保留的存档时间逐个检测视频和照片。
   - 结果列会标注对应的存档时间。
4. 点「② 下载可下载的视频和照片」，会下载所有被选中快照里可用的视频和照片；多个快照产生同名文件时自动加上存档时间后缀，不会互相覆盖。
5. 保存位置默认是 `文档\WaybackVideo`（不再跟在 exe 旁边，避免 exe 从临时目录启动时文件被清理），也可以点界面上的「选择文件夹…」改成任意文件夹；选择会记住，配置存在 `%APPDATA%\WaybackVideo\config.json`。文件按原始网站分文件夹保存：
   ```
   文档\WaybackVideo\   （或者你选的保存文件夹）
     twitter.com/          # 推特/x.com 都归到这里
       videos/             # tweet_推文ID.mp4 / .ts
       photos/             # tweet_推文ID_p1.jpg ...
     <其他网站域名>/
       videos/
       photos/
   ```

## 说明

- 支持原推链接和 Wayback 链接；即使只贴了带日期前缀或日历页链接，也会先用 CDX 解析出所有存档时间，再按「存档时间」下拉框的策略自动保留。
- 也可以直接贴 Wayback 存档页链接（`web.archive.org/web/...`），同样会解析全部存档时间并按策略处理；不支持没有存档的已删除原推。
- 推文照片只抓 `pbs.twimg.com/media/...` 里的配图，不抓头像、表情和视频封面；同一张照片会自动挑存档里画质最高的版本。
- 网络默认自动：读系统代理 / Clash 常见端口（7890、7897、10809 等），也可切「直连」或手动填代理。
- Wayback 在国内可能需要开代理才能连上。
- 支持 mp4 和 m3u8（HLS）：m3u8 会逐个下载存档的片段，用内置 ffmpeg 合成 mp4；如果片段没被存档或合成失败，会尝试合并为 `.ts`（VLC、PotPlayer 等可播放）。
- 下载视频和照片时界面会显示总进度条、百分比和实时速度（视频/照片按字节算速，m3u8 同样按已下片段字节算速）。
- 未签名的 exe 首次运行 Windows 可能弹 SmartScreen，点「更多信息 → 仍要运行」。

## 从源码运行 / 重新打包

```bat
pip install -r requirements.txt pyinstaller
python app.py
pyinstaller --noconfirm --onefile --windowed --name WaybackVideo --collect-all imageio_ffmpeg app.py
```