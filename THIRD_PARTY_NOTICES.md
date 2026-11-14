# 通达信 TCP 协议参考

`backend/trading/quotes.py` 是依据公开协议资料独立编写的 Python 实现，参考
[rustdx_new](https://github.com/quant-camp/rustdx_new/tree/a71adbf33bdf68734b14ba6f758c0dd0a3a6e018)
固定提交 `a71adbf33bdf68734b14ba6f758c0dd0a3a6e018` 的握手、请求、帧长度、signed varint 和报价字段顺序。
该来源声明受 pytdx 启发；本项目没有复制或运行用途受限候选库或 xmtdx。

保留 Copyright (c) 2021 ZJPzjp 以及[完整 MIT 许可](backend/trading/third_party/rustdx_new-MIT.txt)。
许可声明不代表行情数据使用授权或线上服务已验收。源日期、源时刻、个股价格边界、停牌状态及市场准入仍待验证。
