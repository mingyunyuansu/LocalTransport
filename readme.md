# LocalTransport

在同一个 Wi-Fi 或有线局域网内传电影、字幕和整个目录。把 `localtransport.py` 复制到两台电脑，使用 Python 3.9 或更新版本即可。Windows 上可以把下面的 `python3` 换成 `py -3`。

## 第一次传电影

在收电影的电脑上运行，保持终端打开。文件默认保存在用户目录的 `Downloads/LocalTransport` 下。

```sh
python3 localtransport.py receive --name 客厅电脑
```

在发电影的电脑上查看在线接收端。列表会显示设备名、系统、可获取的机型和 IPv4 地址。

```sh
python3 localtransport.py devices
```

只有一台其他接收设备时，直接传文件或目录即可。有多台时，可以输入编号选择，也可以用 `--to` 指定设备名。

```sh
python3 localtransport.py send "Movies/电影.mkv"
python3 localtransport.py send "Movies/整季剧集" --to 客厅电脑
```

发送端在终端显示当前文件的百分比和速度。每个文件发完时都会显示 `100%`，包括空文件。接收端确认收妥整个文件或目录后，发送端会显示总用时和平均速度。接收端会继续等待下一次传输。要交换方向，在另一台启动 `receive` 即可。

## 常用选项

- 指定接收目录，例如 `python3 localtransport.py recv "/Volumes/Media/电影" --name 客厅电脑`。
- 一次发送多项，例如 `python3 localtransport.py send "电影.mkv" "字幕.srt" --to 客厅电脑`。每一项独立确认。
- 如果设备列表为空，可使用接收端启动时显示的 IP，例如 `python3 localtransport.py send "电影.mkv" --to 192.168.1.23`。
- 默认使用 UDP 54321 发现接收端，使用 TCP 54321 传文件。可以在每条命令后加 `--port 55000` 切换到相同端口。两台电脑需要能互访，防火墙需要允许接收端在此局域网接受连接。
- Mac 首次提示访问本地网络时，请允许启动脚本的终端访问。也可以在「系统设置 → 隐私与安全 → 本地网络」调整。[Apple 使用说明](https://support.apple.com/zh-hans/guide/mac-help/mchla4f49138/mac)

## 保存方式

目录保留层级、空目录和零字节文件。发送时会提示并跳过目录内的符号链接、目录联接和特殊文件。已有同名文件或目录时会在发送前提示，可以换接收位置或改名后重试。

接收端直接在目标目录按原名写文件。传目录时，每收完一个文件，接收端会显示「已收完」，这时就可以打开它，后面的文件会继续传。中途断线会移除当时未写完的文件，之前收好的文件和已创建的目录都会保留。

接收端会自动接受连接，适合在自己信任的局域网内开启。
