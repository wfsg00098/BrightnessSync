# 使用ChatGPT进行Vibe Coding以获得的跨系统跨屏幕亮度同步

只能实现高亮度区的观感基本一致，由于gamma不是一对一的关系。

**设备如下：**

- MacBook Pro 2024 M4Pro
- Lenovo Yoga Pro 16 Aura IPH11
- Redmi G Pro 32U 2026

## 默认网络配置

```text
Redmi ADB 地址：192.168.9.106:5555
Windows 地址：192.168.9.107:59000
Mac 地址：192.168.9.100:59001
ADB 路径：/opt/homebrew/bin/adb
BetterDisplay CLI 路径：/opt/homebrew/bin/betterdisplaycli
```

## 文件

```text
gamma_lookup_2_2.py
mac_brightness_sync_gamma.py
win_brightness_sync_gamma.pyw
README.md
```

## 你通常只需要改 TOKEN

两个脚本里默认都有：

```python
TOKEN = os.environ.get("TOKEN", "change-me-long-random")
```

你可以直接在两个脚本里把 `change-me-long-random` 改成同一个字符串，例如：

```python
TOKEN = os.environ.get("TOKEN", "my-secret-token")
```

Mac 和 Windows 两边必须一致。

---

## Mac 端直接运行

```bash
cd /path/to/bd_brightness_sync
python3 mac_brightness_sync_gamma.py
```

Mac 默认会：

```text
监听：0.0.0.0:59001
同步给 Windows：http://192.168.9.107:59000/set
保持 ADB：/opt/homebrew/bin/adb connect 192.168.9.106:5555
```

## Mac LaunchAgent 不需要写一堆环境变量

plist 里只要类似这样即可：

```xml
<key>ProgramArguments</key>
<array>
    <string>/opt/homebrew/bin/python3</string>
    <string>/Users/你的用户名/bd_brightness_sync/mac_brightness_sync_gamma.py</string>
</array>
```

当然你仍然可以用环境变量覆盖默认值，但不是必须。

---

## Windows 端直接运行

```powershell
cd C:\Tools\bd_brightness_sync
pythonw.exe .\win_brightness_sync_gamma.pyw
```

Windows 默认会：

```text
监听：0.0.0.0:59000
同步给 Mac：http://192.168.9.100:59001/set
WIN_MIN=20
WIN_MAX=85
```

如果你之前已经用计划任务启动 `.pyw`，直接替换这个新脚本即可。

---

## BetterDisplay 配置

Set URL：

```text
http://127.0.0.1:59001/redmi/set?percent=<整数百分数>&token=change-me-long-random
```

Get URL：

```text
http://127.0.0.1:59001/redmi/get?token=change-me-long-random&format=plain
```

如果你把脚本里的 token 改成了别的，这里的 token 也要同步改。

---

## Redmi 接口说明

## 设置 Redmi 亮度

```bash
curl "http://127.0.0.1:59001/redmi/set?percent=50&token=change-me-long-random"
```

含义：

```text
输入 master_percent=50
通过固定 gamma 2.2 查表
写入 adb shell settings put global picture_backlight <gamma 后整数>
```

## 读取 Redmi 亮度

```bash
curl "http://127.0.0.1:59001/redmi/get?token=change-me-long-random"
```

如果只要纯文本：

```bash
curl "http://127.0.0.1:59001/redmi/get?token=change-me-long-random&format=plain"
```

返回的是反查后的 `master_percent`，不是 Redmi 原始 `picture_backlight`。

---

## Windows 超过 WIN_MAX 的细节

Windows 端读取 WMI 时：

```text
如果实际 WMI 亮度 > WIN_MAX
只在反向换算时临时 clip 到 WIN_MAX
不会把 Windows 亮度写回 WIN_MAX
```

所以你手动把 Windows 亮度拉高，不会被脚本立刻拉回去。

---

## 健康检查

Mac：

```bash
curl "http://127.0.0.1:59001/health"
```

Windows：

```powershell
curl "http://127.0.0.1:59000/health"
```
