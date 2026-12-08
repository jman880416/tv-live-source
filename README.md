# 电视直播源

红米电视 + 影视仓/TVBox 使用的直播源，央视 + 卫视共 124 个频道条目（每频道多条备用线路）。

## 订阅地址

- M3U：`https://raw.githubusercontent.com/jman880416/tv-live-source/main/live.m3u`
- TXT：`https://raw.githubusercontent.com/jman880416/tv-live-source/main/live.txt`
- 国内慢时换 CDN：把 `raw.githubusercontent.com/jman880416/tv-live-source/main/` 换成 `cdn.jsdelivr.net/gh/jman880416/tv-live-source@main/`

## 电视端使用

影视仓 → 设置 → 配置地址 / 直播地址 → 粘贴上面 M3U 链接 → 确定 → 回首页点「直播」。

## 维护方法

1. 手机 GitHub App 或网页编辑 `live.m3u` / `live.txt`，改频道名后面的 m3u8 地址即可。
2. 保存后提交（commit）。
3. 电视端重启影视仓，或重新加载配置，新源生效。两台电视用同一个链接，同时生效。

## 格式说明

- M3U 首行必须 `#EXTM3U`，频道行 `#EXTINF...` + 下一行 URL，UTF-8 编码。
- TXT 分组行 `分组名,#genre#`，频道行 `频道名,URL`（多地址用 `#` 分隔）。
- EPG：`https://epg.erw.cc/all.xml`；台标：`https://live.fanmingming.cn/tv/`

## 来源

频道地址整理自公开测活仓库 `Qingyxiong/live-sources`（每小时自动测活）。部分线路会失效，属正常现象，每个频道配了多条备用线路，影视仓会自动切换。

第三方直播源仅供个人学习交流，注意版权合规。
