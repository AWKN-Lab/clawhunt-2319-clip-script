# clawhunt-2319-clip-script

ClawHunt #2319（S5-IP-020）样品仓库：会员空间平台 30–60 秒切片脚本生成提示词。

## 内容

- `prompts/ip.clips.v1.md` — 切片脚本生成提示词，版本号 ip.clips.v1，含 2 条虚构 few-shot 示例。
- `src/clips.py` — 切片生成：每期 3 条切片，来自至少 2 个不同章节；时长取整段之和，落在 30–60 秒区间；起止落在整句边界；分支按各章实际可生成窗口判断，某章存在但不足 30 秒时从能生成窗口的章节补足；生成守卫在 `_build_clips()` 内部，公开入口 `generate_clips()` 与直接调用 `_build_clips()` 走同一守卫（先从可信授权查询桩取本期绑定记录并校验，再查 clips scope），无授权直接调用被拒，有绑定记录直接调用经守卫通过才生成；旧内部入口直接调用一律拒绝，无调用方可控制的授权标记；转写稿输入里的 authorization 字段一律丢弃。
- `src/validate.py` — 输出校验：实际执行 JSON Schema 文件（jsonschema 库优先，本机无库时走标准库 schema 执行器，校验行为由 schema 文件驱动）加交叉检查（字幕逐字取自本条切片起止 seq 区间、章节按主章节去重计数、重复起止区间即拦截、Schema 失败即返回不再做语义校验、敏感与占位符排除、时长等于段时长之和、输出前扫原文占位符）。
- `src/guard.py` — 时长守卫（30–60 秒外拒绝）、授权 scope 守卫（scopes 须含 clips）、统一脱敏入口（去掉敏感标记与脱敏占位符段落）、原文占位符检查（`find_raw_placeholders` / `check_no_raw_placeholders`）、可信授权记录检查（只认项目授权记录，样例标记不是授权依据；记录须绑定本期 episode_id 与项目 S5-IP-020，不一致拒绝）、可信授权查询桩（`get_authorization_record`：生产入口，只读本仓 data/episodes.json 里与本期本项目绑定的记录，不读测试登记表；测试登记表 `register_test_authorization_record` 仅测试用，记录只经测试注入路径生效，另见 `get_test_authorization_record`）、L1 草稿复核门禁（`l1_review_gate`：校验不过的草稿不得放行）。
- `schema/clips.schema.json` — 输出 JSON Schema。
- `data/episodes.json` — 5 期虚构样例转写稿（每期 3 章、18 段，含敏感标记与脱敏占位符各 1 处，用于验证排除逻辑），每期附一条绑定本期与项目的授权记录，供授权查询桩读取。
- `data/sample_outputs/` — 5 期虚构样例的运行结果（每期 3 条切片）。
- `scripts/generate_samples.py` — 重新生成 5 期样例输出。
- `scripts/mutation_check.py` — 变异自证（15 个变异）。
- `scripts/check_duration.py` — 时长守卫检查。
- `tests/` — pytest 测试（每条验收标准至少 1 个测试）。

## 运行

```bash
bash setup.sh   # pytest + 变异自证 + 时长守卫 + MANIFEST 核验
```

预期输出，最后一行：

```
SELFTEST: PASS
```

单项：

```bash
python3 -m pytest -q tests/            # 63 passed
python3 scripts/mutation_check.py      # MUTATION CHECK: PASS (15/15 caught)
python3 scripts/check_duration.py      # DURATION CHECK: PASS (15 clips, all 30-60s)
python3 scripts/generate_samples.py    # 重新生成 5 期样例输出
```

Python 3.11+。若本机没有带 pytest 的解释器，`setup.sh` 会建 `.venv` 并安装 `requirements.txt`（只有 pytest）。

## 规则（与任务原文一致）

- 每期默认 3 条切片，尽量来自不同章节，至少 2 个不同章节；章节按每条切片的主章节（起 seq 所在章节）去重计数，重复切片不重复计，跨章切片只计起章一次；3 条切片的起止区间不得重复，同一区间出现两次即不合格；只有 2 个可用章节时同样合法，生成器用 3 段小窗口补足 3 条；分支按各章实际可生成窗口判断，某章存在但不足 30 秒时不计入按章分支，从能生成窗口的章节里补足。
- title 不超过 20 字；hook 是开头 3 秒的钩子文案，不超过 18 字；target_duration_s 在 30–60 之间；subtitle_lines 每行不超过 16 字，文字取自原文，不改写观点，且每行必须逐字取自本条切片起止 seq 区间内的原文；cover_text 不超过 12 字；why 不超过 30 字。
- 不得选取有敏感标记或含脱敏占位符的段落；不得在句子中间开始或结束。
- 只对授权 scopes 含 clips 的项目运行；生成唯一入口不带任何授权参数，生成守卫在 `_build_clips()` 内部，公开入口与直接调用 `_build_clips()` 走同一守卫（先从可信授权查询桩取绑定本期与项目的记录并校验，再查 clips scope），无记录、记录身份不匹配或绕过入口直接调内部生成一律拒绝；测试登记表仅测试注入路径可用，生产查询不读它；转写稿输入里的 authorization 字段一律丢弃，调用方不得自带授权标记；输出作为 L1 草稿进入复核队列，员工确认后才交给剪辑，不得直接对外发送；AI 不计算金额；调用前经统一脱敏入口。Schema 校验失败即返回，不再做语义校验。

## 生产接线点

- 转写稿来源：把 `data/episodes.json` 的结构换成真实脱敏转写稿读取，`Episode.from_dict` 的字段形状不变。
- 提示词调用：`src/prompt.py:render` 生成的提示词接大模型调用，返回的 JSON 再过 `src/validate.py:validate_output`；校验不过的输出进复核队列，不直接采用。
- 脱敏入口：`src/guard.py:desensitize` 目前是桩，按统一脱敏入口的真实接口替换，接口形状不变。输出前另有原文占位符检查（`check_no_raw_placeholders`）：命中 `[已脱敏]`、`[PHONE_1]` 这类原文占位符即拦截。
- 授权 scopes：`src/guard.py:ScopeGuard` 目前读样例数据的 scopes 字段，生产上接项目授权记录。可信授权入口是核心团队持有的项目授权记录（`require_authorization_record` 只认 source 为 project_authorization_record、写明授权方且授予 clips scope 的记录）；记录由 `src/guard.py:get_authorization_record` 查询桩取得，生产入口只读本仓 data/episodes.json 里与本期本项目绑定的记录，不读测试登记表，真实授权服务接入留待生产联调；测试登记表（`register_test_authorization_record`）仅测试用，记录只经测试注入路径（测试代码把合并查询打补丁进 `src.clips`）生效，生产入口不接受它；样例数据里的 scopes 字段与转写稿里的样例标记本身不是授权依据，转写稿输入里的 authorization 字段一律丢弃。草稿先过 L1 复核门禁（`l1_review_gate`，即 `validate_output` 全量校验），复核不过不得放行到下一环节。

## 已知限制

- 样品用确定性规则生成切片（窗口搜索加字段截取），不是大模型调用；提示词文件本身可直接用于大模型，生成结果须再过同一套校验。
- 字幕行按 16 字切分原文，是逐字子串，不改写观点，但切分点可能落在词中间；生产上如需按词切分，在 `split_subtitle_lines` 里加分词，不断言。
- 时长是各段标注时长之和，未做真实音频对齐；生产上以实际剪辑时长复核为准。

## 数据

全部样例与评测数据均为虚构，不含真实个人信息、企业信息与客户名称。
