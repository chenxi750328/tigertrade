# TSK-DEL-0482 设计稿 · 持仓页「操作」tab 开放手工下单（B 方案）

- 单号：`TSK-DEL-0482`（P1，owner=chenzhengxia，dispatcher=陈小九-VP）
- 依据：总裁 2026-11-24 01:12:21 裁 `TSK-DEC-0448` = B（开放手工单 + 二次确认 + 单笔/单日限额）
- 本文性质：**只读设计，不含代码**。所有「现状」格子附可复算命令或行号，无一条写「应该是」。
- 代码基线：`tigertrade/web/positions_server.py`（1050+ 行）、`tigertrade/web/index.html`
- 基线时间：2026-11-24 04:45（+08）

---

## 一、AC 总表

| AC | 判据 | 落点（文件:行） | 用例 ID | 谁来验 | **现状** |
|---|---|---|---|---|---|
| AC1 | 选标的→方向→数量→价格→提交，链路可用 | `index.html:735-800`（表单+提交）、`positions_server.py:1079`（preview）、`:1125`（POST /api/order）、`:981`（place_order） | TC1 | 陈方瑟 | **绿**（仅 STK 单腿 LMT；期权/组合不支持） |
| AC2 | 确认弹窗含 标的/方向/数量/预估金额/预估手续费 五项；确认前不得发出下单请求 | `index.html:753`（preview）→`:757-763`（五项卡片）→`:761`（确认+密码）→`:778`（仅此处 POST） | TC2 / TC2-N1~N3 | 陈方瑟 | **黄**（详见 §二） |
| AC3 | 限额从 config 读、不得硬编码；超限拒并给人话原因；**配置缺失必须拒绝下单** | `positions_server.py:871-872`（限额定义）、`:928-934`（判断） | TC3-1 / TC3-2 / TC3-3 | 陈方瑟 | **红**（详见 §三） |
| AC4 | 未登录返回 401，不接受匿名下单 | `positions_server.py:1045`（`_authed`）、`:1075`、`:1126-1129` | TC4 | 陈方瑟 | **绿**（实测：无 cookie → 401） |
| AC5 | `trading.order_enabled` 默认 false；未开启「操作」tab 只读，**且后端 403** | 全仓不存在（见复算） | TC5-1 / TC5-2 | 陈方瑟 | **红** |
| AC6 | 每笔下单（含失败）写审计：who/what/qty/price/ts/result/reason | `positions_server.py:882`（`_audit`），调用点 `:965 :977 :998 :1003` | TC6-1 / TC6-2 | 陈方瑟 | **黄**（缺 `reason`/`confirm_token`） |
| AC7 | 演练：1 笔全链路 + 失败路径 3 条 | 本文件 §六 | TC7-1~TC7-4 | 陈方瑟 | **红**（无 UI 路径证据） |

**现状复算命令**（全部可重跑）：

```bash
cd /home/cx/tigertrade/web
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H 'Content-Type: application/json' \
     -d '{"symbol":"GLD","side":"BUY","qty":1,"price":300}' http://127.0.0.1:8791/api/order
# → 401   （AC4 绿）

grep -rc "order_enabled" positions_server.py index.html
# → positions_server.py:0  index.html:0   （AC5 红，从零加）

sed -n '871,872p' positions_server.py
# → MAX_NOTIONAL = float(os.environ.get("TG_MAX_NOTIONAL", "5000"))
# → MAX_DAILY    = float(os.environ.get("TG_MAX_DAILY", "10000"))   （AC3 红，兜底值）
```

---

## 二、AC2 现状拆解（黄：结构对，防绕过不够）

**已经是绿的：**
- 五项齐全：`index.html:758-760` 渲染「方向+标的 / 数量@价格 / 预估金额 / 手续费 / 限额快照」。
- 确认前不发单：`preview` 走 `GET /api/order/preview`（`positions_server.py:1079`），内部只调 SDK `preview_order`，**不调 `place_order`**；`POST /api/order` 只在 `index.html:778` 的 `submitOrder()` 里出现，`submitOrder` 只被 `:765` 的确认按钮绑定。
- 二次确认：确认时要求**再输一次登录密码**（`:762` + 后端 `:1135` `tgauth.check_password`）。

**还不够的（改法）：**
1. **可绕过 UI 直接打接口**：`POST /api/order` 不校验「是否先走过 preview」。→ 加**一次性确认 token**（见下）。
2. **token 三绑定**（陈小九 04:20 加硬）：
   - 绑参：`token = HMAC(secret, symbol|side|qty|price|ts)` —— 改任一字段验签失败；
   - 一次性：用后落 `used_tokens`（与审计同 jsonl，存 token 哈希），重放拒；
   - 时效 60s：`ts` 超窗拒。
   - 落点：`preview` 成功且 `is_pass=True` 时签发；`place_order` 入口先验 token 再验密码。
3. **负例必须能判**：`用 P305 那笔换 token → 改 qty 为 10 → 提交` ⇒ **必须拒**（TC2-N2）。

---

## 三、AC3 现状拆解（红：兜底值就是那个「硬编码」）

现状 `positions_server.py:871-872`：

```python
MAX_NOTIONAL = float(os.environ.get("TG_MAX_NOTIONAL", "5000"))   # 单笔上限 USD
MAX_DAILY    = float(os.environ.get("TG_MAX_DAILY", "10000"))    # 单日上限 USD
```

**问题不在「读不读环境变量」，在兜底**：没人配 `TG_MAX_*` 时，系统拿 5000/10000 静默放单 —— 这是一个**没人批准过的额度**。

改法（设计，不迁移兜底）：

```python
notional_limit = cfg.get("trading.max_notional")
if notional_limit is None:
    raise OrderError("限额未配置，已拒绝下单（等 TSK-DEC-0459）")
```

- `os.environ.get(..., "5000")` **整行删除，不做迁移**（迁移＝把没人批的值换个地方继续放单）。
- 数值来源：`TSK-DEC-0459` 总裁裁决后写入 config，本设计**不填任何数值**，占位标注「等 0459」。

**三条用例（不合并，成因不同）：**

| 用例 | 构造 | 期望 |
|---|---|---|
| TC3-1 超限 | `TG_MAX_NOTIONAL=100` 起隔离实例，下一笔 notional $500 | 拒，提示必须出现「100」 |
| TC3-2 单日累计 | 连续下至累计触顶 | 拒，提示含「已用/本笔/上限」三个数 |
| **TC3-3 未配置** | **不设任何 `TG_MAX_*`** | **拒，提示「限额未配置」**（现状：静默放单到 5000 = 风险本身） |

---

## 四、AC5 设计（红→绿，今晚第一刀）

1. config 增 `trading.order_enabled: false`（**默认 false**，写入即 false）。
2. 后端：`POST /api/order` 与 `GET /api/order/preview` 入口先查开关，false ⇒ **403 + `{"ok":false,"error":"下单功能未开启"}`**（不能只在 UI 灰掉）。
3. 前端：开关 false 时「操作」tab 整体只读（输入框 disabled + 提交按钮 disabled + 顶部一行说明）。
4. **双向判据**（陈小九 04:20 加）：
   - TC5-1：前端只读（按钮 disabled）；
   - TC5-2：**直接 curl POST /api/order ⇒ 403**。

---

## 五、AC6 设计（黄→绿）

现状 `_audit` 调用点 4 处（`:965 :977 :998 :1003`），写 `who/what/qty/price/result/ts`，**缺 `reason`**。

改法：
- 统一拒绝入口 `_reject(code, **kw)`：**同一字符串**既 `return` 给前端、又写进 `_audit.reason`（**同源**，禁止后台英文码/前台中文两套）。
- 补字段：`reason`、`confirm_token`（存哈希）、`enabled`（下单时开关值）。
- 失败路径三类都要落：401（未登录）/ 403（开关关）/ 403（token 失效或换参）/ 超限（4xx）。

---

## 六、AC7 演练设计（红）

| 用例 | 路径 | 期望证据 |
|---|---|---|
| TC7-1 | **模拟盘**最小金额真单 1 笔，走 UI 全链路 | 页面订单号 + 券商侧订单 + `_audit` 三条记录对齐 |
| TC7-2 | 超限（TC3-1） | 拒绝提示 + `_audit.reason` 同文 |
| TC7-3 | 未登录（TC4） | 401 + 前端引导登录 |
| TC7-4 | 断网（停服务/断代理） | 前端明确报错，不得静默成功 |

**硬约束（写进交付说明）**：
1. AC2/AC3/AC4/AC7 负例**只用模拟盘隔离实例，禁止碰真实账户 ⟨真实账户·见 accounts.json⟩**；
2. 真实账户已发生的一笔 `GLD BUY 10 @LMT 335.00`（order_id `45424243195383808`，成交 334.5682，02:34:25）**是总裁指令下的人工单，非 UI 路径**，**不作为 AC1/AC7 证据**。

---

## 七、明确排除

| 组件 | 判断 | 理由 |
|---|---|---|
| `_recent_orders`（`:889` 附近） | **不改** | 与 AC1-AC7 无交集，改了只增加验收面 |
| 期权/组合单下单 | **不在本单** | 本单只开 STK 单腿限价；MLEG 组合单通道经实测撮合不了（三次 HELD→CANCELLED 0 成交），另单处理 |

---

## 八、待决与依赖

| 项 | 状态 |
|---|---|
| `TSK-DEC-0459` 限额数值 | **pending**（总裁待裁 A/B/C）→ AC3 数值空着，代码占位标注「等 0459」，**不自行填** |
| 第二席验收 | 已定：陈方瑟（QA，`can_self_verdict=false`），只验不写 |
| 开工顺序 | AC5（止血）→ AC4 → AC3 → AC2 → AC6 → AC7 |

---

## 九、改动面预估（不含代码）

| 文件 | 改动 |
|---|---|
| `positions_server.py` | 开关读取 + 403；限额改 config + 未配置即拒；token 签发/验签/一次性；`_audit` 补三个字段；`_reject` 统一出口 |
| `index.html` | 只读态渲染；确认卡片加 token 隐藏域；错误文案接同源 reason |
| `config`（新文件或现有配置文件） | `trading.order_enabled: false`、`trading.max_notional: null`（等 0459） |
| `docs/` | 交付说明含「AC3 未落地期间的临时值及使用记录」 |

---

## 十、未验项（`pending(DEC-0465)`）

`DEC-0465` 裁定前，对下单链路不得做任何写操作/试单，以下 5 条**不判红、不判绿**，回执里 `ok` 记 `pending`。

| 编号 | 判据 | 未验原因 | 需要什么才能验 |
|---|---|---|---|
| U1 | 已登录 + 开关关 ⇒ 403，reason 指向开关 | 需真发 POST | 登录态 + 一次 POST（被 403 拒） |
| U2 | 已登录 + 密码错 ⇒ 403，reason=密码不正确 | 需真发 POST | 登录态 + 一次 POST（被 403 拒） |
| U3 | 不设 `TG_MAX_NOTIONAL` ⇒ 报错且**下单被拒** | 「启动报错」可静态验；「下单被拒」需 POST | 启动 + 一次 POST |
| U4 | 设 `TG_MAX_NOTIONAL=100` ⇒ 生效且**文案金额实时计算** | 需 POST 触发拒绝才能读到文案 | 一次超限 POST |
| U5 | 审计三态 `reason` 互不相同 | 需三次真实请求才能比较 | 3 次请求 + 读 jsonl |

**交付方式**：交实现 + 用例 + 预期响应体；`curl` 原始输出留空并注明「待 DEC-0465 裁定后补」。

**已经解耦、裁定后可一次跑完的**：U1/U2 共用一次登录；U3 只需一次 POST；U4/U5 可复用同一次超限 POST + 两次不同参数 POST。

---

## 十一、AC v5 变更对照（`intent 62723ef9`，executor 已签 2026-11-24 05:45）

| AC | v4 写法 | **v5 写法** | 对我的影响 |
|---|---|---|---|
| AC2 | 「确认前不得发出下单请求」 | **拆两层**：①结果层（已有去重守卫，`DUP_WINDOW=60`）＋**变异测试**（副本改 `DUP_WINDOW=0` ⇒ 连点 3 次必须产生 3 单 ⇒ 证明该守卫真的在工作）；②来源层：点击 3 次时 **POST 请求数 = 1**，**或**服务端两次都被拒并给可判读原因——**二者择一但必须明写是哪一种** | **本条原本照字面今天就绿**，v5 才逼出真问题。我走**①结果层 + ②前端只发一次**，因为②靠 60 秒窗口本身不安全（窗口过期或价格差一分钱就会重复下单） |
| AC3③ | 缺键拒绝 | **`env -u TG_MAX_NOTIONAL` 与 `env -u TG_MAX_DAILY` 两个都要拦**，任一缺键即拒，不得静默回落 | 我的 `_check_limits()` 要**两个键分别判**，不能只判单笔 |
| AC5 | 禁绑行号？ | **文案命中数 == 1**；密码错 403 的 `error` **等于**该文案；**开关未开的 `error` 不得与它相同**；两处 `_send(403` 文案互不相同 | 三个 403 文案必须**三条不同的字符串**，不能复用同一句 |
| AC6 | 「四处行号」 | **动态量**：`grep -c "_audit("` 减 1（函数定义那行）== 4；**每处 AST 判** `reason`/`who`；失败单 `reason` 与 `error` 表达式不得相同 | 不能用默认参数糊；四处调用点逐处显式传 |
| AC7 | 「模拟盘或最小金额真实单」 | **撤销真实单要求**；改 `order_preview` + **桩住 `place_order`**，且演练前后 `.orders.jsonl` 行数不变 | **真单不在本单范围**，我的交付变成桩级证据 + 行数自证 |
| AC8 | 无 | **基线头必须含 `env` 取值（当前实测 PROD）** | 同一 401/403 在 PROD 与 DEMO 风险不同，基线要写明 |

### v5 下的开工约束（`DEC-0465` 未裁）

**不许**：写 `.orders.jsonl`、发测试单、调 `/api/login`、改 `TG_MAX_NOTIONAL` 生产取值。
**允许**：读代码、静态分析、**夹具/桩上跑两向**。
**自证**：判据要能证明「没碰生产」——相关文件前后 `sha256` 相等。

### U1–U5 状态（不变）

5 条仍 `pending(DEC-0465)`，见 §十。U4/U5 复用同一次超限 POST，但**回执里各记一行、各自引用同一份原始输出**。

---

## 十二、基线头（AC v5 / AC8 要求）

| 项 | 取值 | 复算命令 |
|---|---|---|
| `env` | **PROD** | `grep '^env=' /home/cx/openapicfg_dem/tiger_openapi_config.properties` |
| `tiger_id` | 20157140 | 同上 |
| **config 里的 `account`** | **`⟨模拟盘账户·见 accounts.json⟩`（模拟盘）** | 同上 |
| **代码实际使用的 `account`** | **`⟨真实账户·见 accounts.json⟩`（真实）** | `grep -n 'ACCOUNT =' positions_server.py`（该常量已于 2026-11-24 移除，账户改由 accounts.json 提供） |
| `positions_server.py` sha256 | `c9e72de10192264fe621066e1b15a89770a2a8bceabffa618ab3a335b469a1db` | `sha256sum positions_server.py` |
| `index.html` sha256 | `fc1f1ae2e84fb8a3fa21b95711fce8a8fd81f62dcf254f3dc97d629a8632e6d9` | `sha256sum index.html` |

> **⚠ 基线发现（登记，本次不改）**：配置文件里 `env=PROD` 但 `account=⟨模拟盘账户·见 accounts.json⟩`（模拟盘账号），代码靠 `ACCOUNT` 常量（`:30`）覆盖成真实账号 `⟨真实账户·见 accounts.json⟩`。**这是一处「配置与代码指向不同账户」的结构性隐患**——任何绕过 `ACCOUNT` 常量、直接用 `_cfg` 默认 account 的新代码路径，都会打到模拟盘；反之若哪天常量被改错，会以为在模拟盘上测试而实际打真实账户。**建议单开一单治理，不在 0482 改动面内。**

---

## 十三、AC v5.1（`intent c1ff4b91`，executor 已重签 2026-11-24 05:58）

**AC8 定稿口径（本版唯一变化）**：

1. **env 的唯一合法读取路径 = properties 原文**
   ```bash
   grep '^env=' /home/cx/openapicfg_dem/tiger_openapi_config.properties
   ```
   **禁止从 cfg 对象读**：实测 `getattr(cfg, 'env', None) == None`（文件里写了 `env=PROD`，对象上没解析出来）⇒ 从对象读会得到 None，被误读成「未配置环境」。
2. **禁止 example 件**：不得用 `*.properties.example` / 副本 / 环境变量覆盖来充当基线，基线必须是**服务实际加载的那一份**。
3. **值必须等于真实取值**：基线里写 `env = PROD`，不是「env 已配置」「env 非空」这类无值表述。
4. **兼收**：「值非空」类判据一律要再补一句「值等于什么」——空值静默通过是本轮已知翻车模式（陈方思 `grep` 打到不存在路径 ⇒ 空 ⇒ 看似填了其实空的）。

**本设计稿 §十二 基线表已按此口径，无需改动**（其中 env 一栏本来就是 `grep` 原文 + 具体值 `PROD`）。

**签名状态**：`executor` `intent c1ff4b91` @ 2026-11-24 05:58；上一版 `62723ef9` 因 AC 变更自然失效。
