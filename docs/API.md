# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 查档单动作

`open-archive-ticket`、`accept-archive-inquiry`、`answer-archive-inquiry` 与
`correct-archive-ticket` 是可重放动作，支持 Idempotency-Key；`read-archive-ticket`
为只读动作，每次重新读取单据。入参口径与费用规则见[查档单说明](ARCHIVE.md)。

预约入口的 schema 3 观测帧可用 `groups`/`statuses` 声明同一报价的多联归并，
排序与收件比例区间按独立报价计算；不带归并信息时维持联级口径。
