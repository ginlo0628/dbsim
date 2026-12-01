"""Backend i18n (CONTRACTS.md §53): one catalogue, English by default,
Traditional Chinese when the client sends Accept-Language containing "zh".

    msg(key, **kw)              -> text in the current request's language
    msg(request, key, **kw)     -> text in that request's language
    msg(key, _lang="en", **kw)  -> a fixed language (audit rows are stored in English)
    label(en, zh)               -> {"en": ..., "zh": ...} for bilingual labels

The current language is a ContextVar that the ASGI middleware sets from
Accept-Language for every request; sync endpoints run in the thread pool with
the context copied, so helpers that have no `request` (validation, joins,
replay) still answer in the caller's language. Outside a request (startup
autoload, replay) the language is English.
"""
from contextvars import ContextVar

LANGS = ("en", "zh")
_lang_var = ContextVar("deltasim_lang", default="en")


def lang_from_header(value):
    """'zh-TW,zh;q=0.9' -> 'zh'; anything else -> 'en'."""
    return "zh" if value and "zh" in str(value).lower() else "en"


def set_lang(lang):
    _lang_var.set("zh" if lang == "zh" else "en")


def current_lang():
    return _lang_var.get()


def lang_of(request_or_lang):
    """Language for a Request (Accept-Language), a language code, an
    Accept-Language string, or None (= the current request's language)."""
    if request_or_lang is None:
        return current_lang()
    if isinstance(request_or_lang, str):
        return lang_from_header(request_or_lang) if request_or_lang not in LANGS else request_or_lang
    headers = getattr(request_or_lang, "headers", None)
    if headers is not None:
        return lang_from_header(headers.get("accept-language", ""))
    return current_lang()


MSG = {
    # ---- auth / permissions
    "auth.not_logged_in": {"en": "Not signed in", "zh": "未登入"},
    "auth.admin_required": {"en": "Administrator permission required", "zh": "需要管理員權限"},
    "auth.owner_required": {"en": "Only the scenario owner or an administrator can change this scenario; branch your own copy",
                            "zh": "只有情境擁有者或管理員可以修改這個情境；請開一個自己的分支"},
    "auth.object_owner_required": {"en": "Only the owner or an administrator can change this item; save a copy of your own",
                                   "zh": "只有擁有者或管理員可以修改這個物件；請另存一份自己的"},
    "auth.bad_credentials": {"en": "Incorrect username or password", "zh": "帳號或密碾錯誤".replace("碾", "碼")},
    "auth.old_password_wrong": {"en": "Current password is incorrect", "zh": "舊密碼錯誤"},
    "auth.new_password_empty": {"en": "New password must not be empty", "zh": "新密碼不可為空"},
    # ---- data set / tables / values
    "data.not_loaded": {"en": "No data set is loaded; call /api/load first",
                        "zh": "尚未載入資料，請先呼叫 /api/load"},
    "data.unknown_preset": {"en": "Unknown preset: {preset}", "zh": "未知 preset: {preset}"},
    "data.unknown_table": {"en": "Unknown table: {table}", "zh": "未知資料表: {table}"},
    "data.table_missing": {"en": "The current data set has no {table} table",
                           "zh": "目前的資料集沒有 {table} 表"},
    "data.row_not_found": {"en": "{table}: no row with {key_col} = {key}",
                           "zh": "{table} 找不到 {key_col} = {key}"},
    "data.no_column": {"en": "{table} has no column {col}", "zh": "{table} 沒有欄位 {col}"},
    "data.not_editable": {"en": "{table} is in the {layer} layer and cannot be edited",
                          "zh": "{table} 是{layer}層，不可編輯"},
    "data.enum_only": {"en": "{col} must be one of: {allowed}", "zh": "{col} 只能是 {allowed}"},
    "data.engine_output": {"en": "{table} is engine output, recomputed on every plan, and cannot be edited",
                           "zh": "{table} 是引擎輸出，每次規劃重算，不可編輯"},
    "value.not_number": {"en": "{col} must be a number (got {value})",
                         "zh": "{col} 必須是數字，收到 {value}"},
    "value.not_date": {"en": "{col} must be a date in YYYY-MM-DD format (got {value})",
                       "zh": "{col} 必須是 YYYY-MM-DD 格式的日期，收到 {value}"},
    "change.rolled_back": {"en": "This value could not be applied and was rolled back: {error}",
                           "zh": "此值無法套用，已還原：{error}"},
    # ---- scenarios
    "scenario.not_found": {"en": "Scenario {sid} not found", "zh": "找不到情境 {sid}"},
    "scenario.default_name": {"en": "New scenario", "zh": "新情境"},
    "scenario.base_description": {"en": "Enterprise data (baseline)", "zh": "企業資料（基準）"},
    "scenario.anonymous": {"en": "(unnamed)", "zh": "（未具名）"},
    "scenario.base_readonly": {"en": "Base data cannot be edited directly; branch a scenario first",
                               "zh": "基準資料不可直接修改，請先開分支"},
    # §76 scenario row inserts
    "rows.need_id": {"en": "Row {n} needs an id", "zh": "第 {n} 列缺少 id"},
    "rows.duplicate": {"en": "{table} already has a row {key}", "zh": "{table} 已經有 {key} 這一列"},
    "rows.empty": {"en": "No rows to insert", "zh": "沒有要新增的列"},
    "scenario.base_no_delete": {"en": "The base scenario cannot be deleted", "zh": "基準情境不可刪除"},
    # §73 master refresh / scenario update
    "scenario.limit": {"en": "You already have {n} scenarios (limit {limit}); discard one before opening another",
                       "zh": "你已經有 {n} 個情境（上限 {limit}），請先丟棄一個再開新的"},
    "scenario.stale_commit": {"en": "This scenario reads master version {base_ver} but the base is at {master_ver}; "
                                    "update it to the latest version before committing",
                              "zh": "這個情境還停在主資料第 {base_ver} 版，基準已是第 {master_ver} 版；請先更新到最新版再提交"},
    "scenario.not_stale": {"en": "This scenario already reads the latest master version",
                           "zh": "這個情境已經是最新版的主資料"},
    "scenario.not_direct": {"en": "Only a scenario branched from the base can be updated; its parent decides",
                            "zh": "只有直接從基準資料開出的情境能更新；子情境跟著父情境"},
    "update.unresolved": {"en": "{n} conflicting cell(s) need a choice (mine / theirs) before updating",
                          "zh": "有 {n} 格雙方都改過，請逐格選「用我的／用企業的」再更新"},
    "refresh.nothing": {"en": "The staging tables are empty; nothing to refresh",
                        "zh": "暫存表是空的，沒有可更新的資料"},
    "refresh.no_change": {"en": "The staged data equals the current base; no new version was made",
                          "zh": "暫存的資料和目前基準一樣，沒有產生新版本"},
    "refresh.unknown_table": {"en": "Unknown input table {table}", "zh": "沒有這張輸入表：{table}"},
    "refresh.too_many_rows": {"en": "{table}: the base would exceed the row limit ({n} rows)",
                              "zh": "{table}：基準列數會超過上限（{n} 列）"},
    "refresh.bad_mode": {"en": "mode must be replace or upsert", "zh": "mode 只能是 replace 或 upsert"},
    "refresh.unknown_preset": {"en": "Unknown data set {preset}", "zh": "沒有這個資料集：{preset}"},
    "audit.refresh": {"en": "Master refresh v{ver}: {cells} cells, {added} rows added, {deleted} deleted in {tables} ({ms} ms)",
                      "zh": "主資料更新第 {ver} 版：{cells} 格、新增 {added} 列、刪除 {deleted} 列，涉及 {tables}（{ms} ms）"},
    "audit.update": {"en": "{sid} {name} updated v{from_ver} → v{to_ver}: {cells} cells, {theirs} theirs, {mine} mine",
                     "zh": "{sid} {name} 更新 v{from_ver} → v{to_ver}：{cells} 格，{theirs} 格用企業的、{mine} 格用我的"},
    "scenario.base_no_commit": {"en": "The base scenario cannot be committed", "zh": "基準情境不可提交"},
    "scenario.commit_recompute_failed": {
        "en": "The commit was written to {parent} but the replan failed: {error}",
        "zh": "提交已寫入 {parent}，但重算失敗：{error}"},
    # ---- customer demand
    "demand.default_customer": {"en": "New customer", "zh": "新客戶"},
    "demand.no_forecast_table": {"en": "This data set has no ForecastDetail table",
                                 "zh": "此資料集沒有 ForecastDetail 表"},
    "demand.no_product_map": {"en": "This data set has no ProductToEDPart table",
                              "zh": "此資料集沒有 ProductToEDPart 表"},
    "demand.month_format": {"en": "month must be in YYYY-MM format", "zh": "month 格式必須是 YYYY-MM"},
    "demand.qty_number": {"en": "qty must be a number", "zh": "qty 必須是數字"},
    "demand.product_unmapped": {"en": "Product {product} has no EDPart mapping in ProductToEDPart",
                                "zh": "產品 {product} 在 ProductToEDPart 裡沒有對應的 EDPart"},
    "demand.no_node": {"en": "Could not determine which node this demand belongs to",
                       "zh": "無法決定這筆需求要掛在哪個節點"},
    "demand.rolled_back": {"en": "This demand could not be applied and was rolled back: {error}",
                           "zh": "此需求無法套用，已還原：{error}"},
    # ---- network / BOM / pivot
    "net.part_required": {"en": "part is required", "zh": "part 必填"},
    "net.part_not_found": {"en": "Part {part} not found", "zh": "料號 {part} 不存在"},
    "net.node_not_found": {"en": "Node {node} not found", "zh": "節點 {node} 不存在"},
    "promise.node_required": {"en": "node (PART@SITE) or part + site is required",
                              "zh": "必須給 node（PART@SITE）或 part + site"},
    "promise.qty_positive": {"en": "qty must be a positive number", "zh": "qty 必須是正數"},
    "promise.date_required": {"en": "date (or due_date) is required, in YYYY-MM-DD format",
                              "zh": "必須給 date（或 due_date），格式為 YYYY-MM-DD"},
    "pegging.too_large": {"en": "Whole-network full-level pegging is not computed on a network of {nodes} nodes; "
                                "use WhereConsumedForDemand / WhereConsumed with an owner (a demand or a part)",
                          "zh": "{nodes} 個節點的網路不做整網全階釘對；請改用 WhereConsumedForDemand／"
                                "WhereConsumed 並指定 owner（需求或料號）"},
    "pegging.owner_required": {"en": "{table} is computed only for an owner: pass owner=<{owner}>",
                               "zh": "{table} 只對指定的 owner 計算：請帶 owner=<{owner}>"},
    "bom.direction": {"en": "direction must be down or up", "zh": "direction 只能是 down 或 up"},
    "bop.kind": {"en": "kind must be one of {kinds}", "zh": "kind 只能是 {kinds} 其中之一"},
    "bom.as_of": {"en": "as_of must be a date in YYYY-MM-DD format", "zh": "as_of 必須是 YYYY-MM-DD"},
    "pivot.measure": {"en": "measure must be one of: {allowed}", "zh": "measure 只能是 {allowed}"},
    "pivot.bucket": {"en": "bucket must be week or month", "zh": "bucket 只能是 week 或 month"},
    "pivot.hint": {
        "en": "Under lot-for-lot the projected balance is refilled to the target every period, so "
              "the time buckets look identical; the difference shows in days late / planned orders "
              "on the left, or switch the measure to Planned receipt or Demand to see the timing change.",
        "zh": "期末結存在 lot-for-lot 下每期都被計畫單補回水位，所以時間桶看不出差異；"
              "差異在左側的遲交天數／計畫單數，或把量值切到「計畫收料」「需求」看時間分布的變化。"},
    # ---- worksheets / workbooks
    "ws.source_required": {"en": "worksheet is missing source", "zh": "worksheet 缺少 source"},
    "ws.kind_unsupported": {
        "en": "Unsupported worksheet kind: {kind} (use table, pivot, crosstab, network or bom)",
        "zh": "不支援的工作表 kind: {kind}（只能是 table／pivot／crosstab／network／bom）"},
    "ws.default_name": {"en": "New worksheet", "zh": "新工作表"},
    "ws.not_found": {"en": "Worksheet {id} not found", "zh": "工作表 {id} 不存在"},
    "wb.default_name": {"en": "New workbook", "zh": "新工作簿"},
    "wb.default_dashboard_name": {"en": "New dashboard", "zh": "新儀表板"},
    "wb.not_found": {"en": "Workbook {id} not found", "zh": "工作簿 {id} 不存在"},
    # ---- derived tables (§67)
    "derived.not_found": {"en": "Derived table {id} not found", "zh": "衍生表 {id} 不存在"},
    "derived.bad_id": {"en": "Invalid derived table id {id}: dv_ followed by 1-40 of a-z, 0-9 or _",
                       "zh": "衍生表 id {id} 不合法：dv_ 開頭，後接 1–40 個 a-z、0-9 或 _"},
    "derived.exists": {"en": "Derived table {id} already exists", "zh": "衍生表 {id} 已存在"},
    "derived.name_required": {"en": "Derived table name is required", "zh": "衍生表需要名稱"},
    "derived.unknown_source": {"en": "Unknown source table {table}", "zh": "來源表 {table} 不存在"},
    "derived.cycle": {"en": "Derived tables must not reference each other in a cycle: {path}",
                      "zh": "衍生表不可循環引用：{path}"},
    "derived.depth": {"en": "Derived table chain is deeper than {max} levels", "zh": "衍生表相依鏈超過 {max} 層"},
    "derived.in_use": {"en": "Derived table is used by {ids}; delete or change those first",
                       "zh": "衍生表被 {ids} 引用，請先刪除或修改那些表"},
    "derived.publish_admin": {"en": "Only an administrator can set or run publish",
                              "zh": "只有管理員可以設定或執行 publish"},
    "derived.publish_dest_invalid": {"en": "Publish destination {table} must be an input table that is not a decision table",
                                     "zh": "publish 目的表 {table} 必須是輸入層且不是決策表"},
    "derived.publish_not_set": {"en": "Derived table {id} has no publish target", "zh": "衍生表 {id} 沒有設定 publish"},
    "derived.no_column": {"en": "Column {col} does not exist in the derived table's rows",
                          "zh": "衍生表的列裡沒有欄位 {col}"},
    "derived.planner_required": {"en": "Planner or administrator permission required",
                                 "zh": "需要規劃人員或管理員權限"},
    # ---- joins
    "join.no_column": {"en": "\"{table}\" has no column {col}", "zh": "「{table}」沒有欄位 {col}"},
    "join.left_missing": {"en": "Join column \"{col}\" is not in the base table or an earlier join",
                          "zh": "對應欄「{col}」不在主表或前面的連接欄裡"},
    "join.aggregates_required": {"en": "mode=aggregate needs at least one aggregates entry",
                                 "zh": "mode=aggregate 至少要一個 aggregates"},
    "join.suggest_ok": {"en": "Matched by column name", "zh": "依欄名對應"},
    "join.suggest_none": {"en": "No matching column names; set the pairs manually",
                          "zh": "找不到可對應的欄名，請手動指定"},
    "join.right_required": {"en": "right is required", "zh": "right 必填"},
    "join.left_required": {"en": "left_cols or left is required", "zh": "left_cols 或 left 必填"},
    # ---- crosstab
    "ct.rows_required": {"en": "crosstab.rows needs at least one row dimension",
                         "zh": "crosstab.rows 至少要一個列維度"},
    "ct.values_required": {"en": "crosstab.values needs at least one value",
                           "zh": "crosstab.values 至少要一個值"},
    "ct.dim_missing": {"en": "crosstab dimension column {col} does not exist",
                       "zh": "crosstab 維度欄位 {col} 不存在"},
    "ct.value_missing": {"en": "crosstab value column {col} does not exist",
                         "zh": "crosstab 值欄位 {col} 不存在"},
    "ct.all": {"en": "(All)", "zh": "（全部）"},
    "ct.blank": {"en": "(Blank)", "zh": "（空白）"},
    "agg.sum": {"en": "sum", "zh": "加總"},
    "agg.count": {"en": "count", "zh": "筆數"},
    "agg.avg": {"en": "average", "zh": "平均"},
    "agg.max": {"en": "max", "zh": "最大"},
    "agg.min": {"en": "min", "zh": "最小"},
    "agg.distinct": {"en": "distinct", "zh": "不重複"},
    # ---- admin / users
    "admin.status_values": {"en": "status must be one of all, active, committed, discarded, archived",
                            "zh": "status 只能是 all／active／committed／discarded／archived"},
    "user.username_empty": {"en": "Username must not be empty", "zh": "帳號不可為空"},
    "user.role_invalid": {"en": "role must be one of planner, admin, am, buod, ppd",
                          "zh": "role 只能是 planner／admin／am／buod／ppd"},
    # ---- §55 what-if columns / month values
    "data.col_not_whatif": {"en": "{col} of {table} cannot be changed in a scenario (editable: {allowed})",
                            "zh": "{table} 的 {col} 不可在情境中修改（可改：{allowed}）"},
    "value.not_month": {"en": "{col} must be a month in YYYY-MM format (got {value})",
                        "zh": "{col} 必須是 YYYY-MM 格式的月份，收到 {value}"},
    # ---- §56 demand conversion
    "conv.no_jdp_mapping": {"en": "no JDP mapping for product {product}",
                            "zh": "產品 {product} 沒有 JDP 對應"},
    "conv.no_snp_mapping": {"en": "no SNP mapping under {jdp}", "zh": "{jdp} 之下沒有 SNP 對應"},
    "conv.no_gdpw": {"en": "no GDPW for TM6 {tm6} ({snp}); wafers not computed",
                     "zh": "TM6 {tm6}（{snp}）沒有 GDPW，無法換算片數"},
    "conv.no_yield": {"en": "no yield values for {snp}; yield 1.0 used",
                      "zh": "{snp} 沒有良率資料，以 1.0 計算"},
    "conv.equal_split": {"en": "no Planning BOM ratio under {jdp}; equal split used",
                         "zh": "{jdp} 之下沒有 Planning BOM 比例，改為平均拆分"},
    "demand.alloc_month_past": {"en": "AllocMonth {month} is in the past ({row})",
                                "zh": "AllocMonth {month} 已是過去月份（{row}）"},
    "demand.nothing_to_publish": {"en": "No draft allocations to publish",
                                  "zh": "沒有可發布的草稿配置"},
    "audit.convert": {"en": "Demand conversion ({version}): {converted} demands, {allocations} "
                            "allocations, {kept} edits kept",
                      "zh": "需求轉換（{version}）：{converted} 筆需求、{allocations} 筆配置、保留 {kept} 筆修改"},
    "audit.publish": {"en": "Published {published} allocations as {rows} forecast rows ({category})",
                      "zh": "發布 {published} 筆配置為 {rows} 筆預測（{category}）"},
    # ---- §57 balance / CASD
    "balance.level": {"en": "level must be PBOM, CASD, SNP, JDP or CASDP", "zh": "level 只能是 PBOM／CASD／SNP／JDP／CASDP"},
    "casd.place_role": {"en": "Only an administrator, planner or BUOD can change where CASD is placed",
                        "zh": "只有管理員、planner 或 BUOD 可以更改 CASD 擺放位置"},
    "casd.place_by": {"en": "by must be one of {bys}", "zh": "by 只能是 {bys} 其中之一"},
    "balance.from": {"en": "from must be a month in YYYY-MM format", "zh": "from 必須是 YYYY-MM"},
    "casd.rows_required": {"en": "rows must not be empty", "zh": "rows 不可為空"},
    "casd.bad_row": {"en": "row {i}: node (part@site), month (YYYY-MM) and a non-negative qty are required",
                     "zh": "第 {i} 列：需要 node（料號@站點）、month（YYYY-MM）與非負的 qty"},
    "audit.casd": {"en": "Published {written} CASD ceilings ({category})",
                   "zh": "發布 {written} 筆 CASD 天花板（{category}）"},
    # ---- §60 product groups
    "groups.default_locked": {"en": "The default group cannot be deleted; every node without a group falls back to it",
                              "zh": "default 群組不可刪除；沒有群組的節點都回落到它"},
    "groups.exists": {"en": "Product group {id} already exists", "zh": "產品群組 {id} 已存在"},
    "groups.not_found": {"en": "Product group {id} not found", "zh": "產品群組 {id} 不存在"},
    "groups.bad_list": {"en": "{col} must be a comma-separated list of names (got {value})",
                        "zh": "{col} 必須是逗號分隔的名稱清單，收到 {value}"},
    "groups.id_empty": {"en": "Group id must not be empty", "zh": "群組名稱不可為空"},
    "groups.bad_id": {"en": "Group id {id} is not valid: 1-64 characters, letters, digits, space, "
                            "_ . - only, starting with a letter or digit, and not a reserved word",
                      "zh": "群組名稱 {id} 不合法：1–64 字元，只能用字母、數字、空白、_ . -，"
                            "需以字母或數字開頭，且不可為保留字"},
    "groups.col_locked": {"en": "{col} of a product group cannot be changed", "zh": "產品群組的 {col} 不可修改"},
    # ---- algorithm knobs (§61.5)
    "knobs.catalog_missing": {"en": "The knob catalog (data/knobs_catalog.json) is missing",
                              "zh": "找不到開關對照表（data/knobs_catalog.json）"},
    "knobs.catalog_bad": {"en": "The knob catalog could not be read: {error}",
                          "zh": "開關對照表無法讀取：{error}"},
    "knobs.out_of_range": {"en": "{col} must be a whole number between {lo} and {hi}",
                           "zh": "{col} 必須是 {lo} 到 {hi} 之間的整數"},
    "audit.group_add": {"en": "Added product group {id} (copied from {source})",
                        "zh": "新增產品群組 {id}（複製自 {source}）"},
    "audit.group_delete": {"en": "Deleted product group {id}", "zh": "刪除產品群組 {id}"},
    "audit.group_example": {"en": "Loaded the example product-group profiles: {n} rows written",
                            "zh": "載入產品群組範例設定：寫入 {n} 列"},
    "audit.group_patch": {"en": "Product group {id}: {cells} cells changed", "zh": "產品群組 {id}：修改 {cells} 格"},
    "user.password_empty": {"en": "Password must not be empty", "zh": "密碼不可為空"},
    "user.exists": {"en": "User {username} already exists", "zh": "帳號 {username} 已存在"},
    "user.no_self_delete": {"en": "You cannot delete your own account", "zh": "不可刪除自己"},
    "user.last_admin": {"en": "The last administrator cannot be deleted", "zh": "不可刪除最後一個管理員"},
    "user.not_found": {"en": "User {username} not found", "zh": "使用者 {username} 不存在"},
    # ---- static / build
    "page.not_generated": {"en": "{name} has not been generated", "zh": "{name} 尚未產生"},
    "static.not_found": {"en": "{name} does not exist", "zh": "{name} 不存在"},
    "web.not_built": {"en": "web/dist has not been built: cd web && npm ci && npm run build",
                      "zh": "web/dist 尚未建置：cd web && npm ci && npm run build"},
    # ---- audit summaries (stored in English; zh kept for completeness)
    "audit.login": {"en": "{user} signed in", "zh": "{user} 登入"},
    "audit.password_self": {"en": "{user} changed their own password", "zh": "{user} 修改自己的密碼"},
    "audit.load": {"en": "Loaded data set {preset} ({nodes} nodes)", "zh": "載入資料集 {preset}（{nodes} 節點）"},
    "audit.restore": {"en": "Restored {scenarios} scenarios and {events} events ({failed} skipped) in {ms} ms",
                      "zh": "還原 {scenarios} 個情境、{events} 筆事件（{failed} 筆略過），{ms} ms"},
    "audit.branch": {"en": "Branched {sid} \"{name}\" from {parent}", "zh": "從 {parent} 開分支 {sid}「{name}」"},
    "audit.discard": {"en": "Discarded {sid} \"{name}\"", "zh": "丟棄 {sid}「{name}」"},
    "audit.commit": {"en": "Committed {sid} \"{name}\" into {parent}: {cells} cells, {rows} rows",
                     "zh": "提交 {sid}「{name}」→ {parent}：{cells} 格、{rows} 列"},
    "audit.commit_failed": {"en": "Commit of {sid} \"{name}\" into {parent}: replan failed: {error}",
                            "zh": "提交 {sid}「{name}」→ {parent} 後重算失敗：{error}"},
    "audit.simulate": {"en": "Simulation: {applied} applied, {failed} failed",
                       "zh": "執行模擬：套用 {applied} 筆、失敗 {failed} 筆"},
    "audit.demand": {"en": "Added customer demand {customer}/{product} {month} x {qty} -> {node}",
                     "zh": "新增客戶需求 {customer}／{product} {month} × {qty} → {node}"},
    "audit.control_save": {"en": "Control tables saved: {n} rows", "zh": "控制表落地：{n} 列"},
    "audit.user_create": {"en": "Created user {username} ({role})", "zh": "新增使用者 {username}（{role}）"},
    "audit.user_delete": {"en": "Deleted user {username}", "zh": "刪除使用者 {username}"},
    "audit.user_reset": {"en": "Reset password for {username}", "zh": "重設 {username} 的密碼"},
    # ---- §77 user tables / SQL worksheets
    "ut.no_database": {"en": "The user-table database {db} is not ready: run tools/init_db.py once ({error})",
                       "zh": "自建表資料庫 {db} 尚未建立：請先執行一次 tools/init_db.py（{error}）"},
    "ut.not_found": {"en": "User table {name} not found", "zh": "自建表 {name} 不存在"},
    "ut.table_exists": {"en": "A table named {name} already exists", "zh": "已有名為 {name} 的表"},
    "ut.bad_table_name": {"en": "Invalid table name {name}: a letter, then letters, digits or _ (at most 48), not starting with ref_",
                          "zh": "表名 {name} 不合法：英文字母開頭，後接英數字或 _（最多 48 字），且不能以 ref_ 開頭"},
    "ut.bad_column": {"en": "Column #{index} is not an object", "zh": "第 {index} 個欄位不是物件"},
    "ut.bad_column_name": {"en": "Invalid column name {name}: a letter, then letters, digits or _ (at most 64)",
                           "zh": "欄名 {name} 不合法：英文字母開頭，後接英數字或 _（最多 64 字）"},
    "ut.bad_type": {"en": "Column {name}: unknown type {type} (one of {types})",
                    "zh": "欄位 {name}：不認識的型別 {type}（可用 {types}）"},
    "ut.bad_column_opt": {"en": "Column {name}: invalid {opt}", "zh": "欄位 {name}：{opt} 設定不合法"},
    "ut.no_columns": {"en": "A table needs at least one column", "zh": "表至少要有一個欄位"},
    "ut.too_many_columns": {"en": "At most {max} columns", "zh": "最多 {max} 個欄位"},
    "ut.dup_column": {"en": "Column {name} appears twice", "zh": "欄位 {name} 重複"},
    "ut.bad_key": {"en": "Invalid key {key}: 1-4 distinct columns", "zh": "主鍵 {key} 不合法：1–4 個不重複的欄位"},
    "ut.key_not_column": {"en": "Key column {col} is not a column of the table", "zh": "主鍵欄 {col} 不在表的欄位裡"},
    "ut.key_long_text": {"en": "Key column {col} cannot be long_text", "zh": "主鍵欄 {col} 不能是 long_text"},
    "ut.key_too_wide": {"en": "The key is too wide for MariaDB (3072 bytes): use fewer text columns",
                        "zh": "主鍵太寬（MariaDB 上限 3072 bytes）：請減少文字欄"},
    "ut.key_not_unique": {"en": "{n} key values appear more than once; fix them before changing the key",
                          "zh": "有 {n} 組主鍵值重複；請先修正再改主鍵"},
    "ut.drop_key_column": {"en": "Column {col} is part of the key and cannot be dropped", "zh": "欄位 {col} 是主鍵的一部分，不能刪除"},
    "ut.type_change_bad": {"en": "Cannot change the type of {col}: {n} stored values do not fit ({sample})",
                           "zh": "無法改變 {col} 的型別：有 {n} 個既有值不符（{sample}）"},
    "ut.confirm_drop": {"en": "To drop table {name}, pass confirm={name}", "zh": "刪除表 {name} 時要帶 confirm={name}"},
    "ut.unknown_column": {"en": "Unknown column {col}", "zh": "沒有欄位 {col}"},
    "ut.bad_op": {"en": "Unknown operation {op}", "zh": "不認識的操作 {op}"},
    "ut.bad_ops": {"en": "ops must be a list", "zh": "ops 必須是陣列"},
    "ut.bad_op_row": {"en": "Each operation and its row must be objects", "zh": "每個操作與它的列都必須是物件"},
    "ut.batch_too_big": {"en": "At most {max} rows in one batch", "zh": "一個批次最多 {max} 列"},
    "ut.no_edit_permission": {"en": "Your role cannot edit table {name}", "zh": "你的角色不能修改表 {name}"},
    "ut.row_missing": {"en": "Row _id {id} does not exist (deleted?)", "zh": "_id {id} 這列不存在（被刪了？）"},
    "ut.key_missing": {"en": "No row with key {key}", "zh": "沒有主鍵為 {key} 的列"},
    "ut.need_id_or_key": {"en": "Give _id or the key columns", "zh": "要給 _id 或主鍵欄位"},
    "ut.conflict": {"en": "{col} was changed by someone else: you saw {seen}, it is now {now}",
                    "zh": "{col} 已被別人改過：你看到的是 {seen}，現在是 {now}"},
    "ut.v_required": {"en": "{col} is required", "zh": "{col} 必填"},
    "ut.key_taken": {"en": "Key {key} already exists", "zh": "主鍵 {key} 已存在"},
    "ut.key_swap": {"en": "Two rows swap their keys in one batch; do it in two steps",
                    "zh": "同一批次裡有兩列互換主鍵；請分兩次做"},
    "ut.v_lookup": {"en": "{value} is not a valid {col} (not found in its lookup table)",
                    "zh": "{value} 不是有效的 {col}（對照表裡找不到）"},
    "ut.lookup_missing": {"en": "Lookup table {table} does not exist", "zh": "對照表 {table} 不存在"},
    "ut.v_too_long": {"en": "{col}: longer than {max} characters", "zh": "{col}：超過 {max} 個字"},
    "ut.v_number": {"en": "{col}: not a number", "zh": "{col}：不是數字"},
    "ut.v_int": {"en": "{col}: not a whole number", "zh": "{col}：不是整數"},
    "ut.v_min": {"en": "{col}: below the minimum {min}", "zh": "{col}：小於下限 {min}"},
    "ut.v_max": {"en": "{col}: above the maximum {max}", "zh": "{col}：大於上限 {max}"},
    "ut.v_date": {"en": "{col}: not a date (YYYY-MM-DD)", "zh": "{col}：不是日期（YYYY-MM-DD）"},
    "ut.v_month": {"en": "{col}: not a month (YYYY-MM)", "zh": "{col}：不是月份（YYYY-MM）"},
    "ut.v_datetime": {"en": "{col}: not a date and time", "zh": "{col}：不是日期時間"},
    "ut.v_bool": {"en": "{col}: not yes / no", "zh": "{col}：不是 是／否"},
    "ut.v_type": {"en": "{col}: unsupported type", "zh": "{col}：不支援的型別"},
    "ut.v_choice": {"en": "{col}: must be one of {choices}", "zh": "{col}：必須是 {choices} 其中之一"},
    "ut.bulk_nothing": {"en": "Nothing to change", "zh": "沒有要改的欄位"},
    "ut.bulk_numeric": {"en": "{col}: add / multiply needs a number column and a number",
                        "zh": "{col}：加減乘需要數字欄位和數字"},
    "ut.bad_file": {"en": "Cannot read the file: {error}", "zh": "讀不了這個檔案：{error}"},
    "ut.bad_file_type": {"en": "{name}: only .xlsx, .csv or .tsv", "zh": "{name}：只接受 .xlsx、.csv、.tsv"},
    "ut.no_matching_columns": {"en": "No header in the file matches a column name or label",
                               "zh": "檔案的標題列沒有任何一欄對得上欄名或顯示名稱"},
    "ut.export_hint": {"en": "Edit the data sheet and upload it again: rows match on _id, else on the key; put 1 in a _delete column to delete a row.",
                       "zh": "改 data 工作表後再上傳：有 _id 就用 _id 對，沒有就用主鍵對；要刪除的列在 _delete 欄填 1。"},
    "ut.batch_missing": {"en": "Batch {id} not found", "zh": "批次 {id} 不存在"},
    "ut.batch_undone": {"en": "Batch {id} was already undone by batch {by}", "zh": "批次 {id} 已被批次 {by} 復原過"},
    "ut.undo_conflict": {"en": "{n} rows changed after this batch (_id {ids}); undo would overwrite them",
                         "zh": "這個批次之後有 {n} 列又被改過（_id {ids}）；復原會蓋掉別人的修改"},
    "ut.undo_note": {"en": "undo of batch {id}", "zh": "復原批次 {id}"},
    "ut.sql_empty": {"en": "The SQL is empty", "zh": "SQL 是空的"},
    "ut.sql_too_long": {"en": "The SQL is longer than 20,000 characters", "zh": "SQL 超過 20,000 字"},
    "ut.sql_select_only": {"en": "Only one SELECT (or WITH ... SELECT) statement is allowed",
                           "zh": "只能是一句 SELECT（或 WITH ... SELECT）"},
    "ut.sql_one_statement": {"en": "Only one statement is allowed", "zh": "只能有一句 SQL"},
    "ut.sql_exec_comment": {"en": "Executable comments (/*! ... */) are not allowed", "zh": "不允許可執行註解（/*! ... */）"},
    "ut.sql_error": {"en": "SQL error: {error}", "zh": "SQL 錯誤：{error}"},
    "ut.unknown_ref": {"en": "{name}: no DbSim table of that name", "zh": "{name}：DbSim 沒有這張表"},
    "ut.refs_unavailable": {"en": "DbSim tables are not available here", "zh": "這裡讀不到 DbSim 的表"},
    "ut.inline_needs_planner": {"en": "Running unsaved SQL needs planner or administrator permission",
                                "zh": "執行未儲存的 SQL 需要規劃人員或管理員權限"},
    "ut.not_sql_sheet": {"en": "Worksheet {id} is not a SQL worksheet", "zh": "工作表 {id} 不是 SQL 工作表"},
    "ut.not_editable": {"en": "Value {value} of this pivot is not editable: {reason}",
                        "zh": "這個 pivot 的值 {value} 不能改：{reason}"},
    "ut.edit_no_mapping": {"en": "no edit target is declared", "zh": "沒有宣告寫回哪張表"},
    "ut.edit_bucket": {"en": "a dimension uses a date bucket", "zh": "有維度用了日期桶"},
    "ut.edit_key_mismatch": {"en": "the dimensions ({dims}) are not the key of {table} ({key})",
                             "zh": "維度（{dims}）不等於 {table} 的主鍵（{key}）"},
    "ut.edit_column_missing": {"en": "{table} has no column {col}", "zh": "{table} 沒有欄位 {col}"},
    "ut.edit_grain": {"en": "a cell adds up {n} rows", "zh": "有一格加總了 {n} 列"},
    "ut.edit_role": {"en": "your role cannot edit {table}", "zh": "你的角色不能修改 {table}"},
    "ut.edit_all_key": {"en": "the column key is (All) or (Blank)", "zh": "欄鍵是（全部）或（空白）"},
}


def msg(req_or_key, key=None, _lang=None, **kw):
    """Localised text. `msg(key, **kw)` uses the current request's language;
    `msg(request, key, **kw)` that request's; `_lang` forces one."""
    if key is None:
        req, key = None, req_or_key
    else:
        req = req_or_key
    lang = _lang if _lang in LANGS else lang_of(req)
    entry = MSG.get(key)
    if entry is None:
        return key
    text = entry.get(lang) or entry["en"]
    try:
        return text.format(**kw) if kw else text
    except (KeyError, IndexError, ValueError):
        return text


def label(en, zh=None):
    return {"en": en, "zh": zh if zh is not None else en}
