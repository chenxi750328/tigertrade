# Tiger API 配置模板（DEMO 账户）

本目录只是模板，里面的账号和密钥都是占位值，**必须换成你自己的**。

1. 在老虎开放平台申请开发者账号，拿到 `tiger_id`、私钥和 DEMO 模拟账户号。
2. 把本目录复制为仓库根下的 `openapicfg_dem/`：
   - Linux / WSL：`cp -r openapicfg_dem.example openapicfg_dem`
   - Windows PowerShell：`Copy-Item -Recurse openapicfg_dem.example openapicfg_dem`
3. 编辑 `openapicfg_dem/tiger_openapi_config.properties`，填入你自己的值。
4. 在老虎后台把 DEMO 账户授权给你的 `tiger_id`，否则会报授权错误。步骤见 `docs/后台看不到订单_必读_授权配置步骤.md`。

`openapicfg_dem/` 已被 `.gitignore` 排除，不要把真实凭证提交到仓库。

综合账户（`python src/tiger1.py c`）读取的是 `openapicfg_com/`，格式相同，可按同样方式从本模板复制。
