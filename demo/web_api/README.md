# DataHub Web 演示（stock-dashboard 侧）

演示 stock-dashboard 作为**客户端**消费 DataHub 只读接口：只需要「地址 + 令牌」，
不 import data_hub，也不需要本地放模板。

## 它证明了什么

| 角色 | 职责 |
|---|---|
| DataHub | 出数据、出令牌、出单文件模板、算新鲜度 |
| 本仓库 | 拿地址和令牌取数，把结果填进模板导出 |

模板由 DataHub 托管（`GET /app?raw=1`），客户端**不复制、不改写**。
DataHub 改一次页面，所有客户端导出的文件自动跟着变。

## 用法

先在 DataHub 侧起服务并签发一条只读令牌：

```bash
cd ../datahub-multi-tier
python -m data_hub.web --serve                       # 另开一个终端
python -m data_hub.web token issue --label dashboard --scope data:read --ttl-days 7
```

回到本仓库：

```bash
export DH_WEB_BASE=http://127.0.0.1:8787
export DH_WEB_TOKEN=dhk_xxxxxxxx

python demo/web_api/export_from_web.py --dataset margin_daily \
    --out demo/web_api/dashboard_demo.html
```

产物是一个**自包含 HTML**（单个文件，内联 CSS/JS，内嵌当日数据），
双击就能看，也可以直接发给别人。

## 换数据集

```bash
python demo/web_api/export_from_web.py --dataset edb_series \
    --param series_id=US.IORB --param limit=60 --out /tmp/edb.html
```

可用数据集与参数以 DataHub 的 `GET /api/datasets` 返回为准。

## 页面上的三种颜色

| 颜色 | 含义 | 判定 |
|---|---|---|
| 绿 | 最新 | 未到 `expires_at` |
| 黄 | 待更新 | 过了 `expires_at`，但没超 `stale_after_hours` |
| 红 | 已过期 | 超过宽限期 |

颜色由页面按 `expires_at` + `stale_after_hours` **当场算**，不信任缓存里写死的
`status`，所以离线打开三天后再看，颜色也是对的。

## 两个版本

- **在线版**：浏览器打开 `http://127.0.0.1:8787/app`，页面上填令牌，实时刷新
- **导出版**：本脚本产出的文件，内嵌缓存，打开即渲染，后台能刷就刷

同一份模板，两种分发方式。