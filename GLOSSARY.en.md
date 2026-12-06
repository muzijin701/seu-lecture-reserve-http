# Lecture Reservation Glossary

[简体中文](GLOSSARY.md) · [Documentation index](docs/README.en.md) · [Business rules](docs/requirements.en.md) · [Query strategy](docs/thread-query-strategy.en.md)

This glossary standardizes domain terminology. Specific conditions, timings, and retry budgets are defined in the business rules and query strategy documents.

## Accounts and UI

| Term | Meaning |
| --- | --- |
| Console (管理台) | The web UI for adding, configuring, and monitoring university accounts; supports **local mode** and **server mode**. |
| Automatic reservation client (自动预约客户端) | The program that replaces the university frontend and books lectures automatically according to each account's configuration. |
| Admin account (管理员账号) | Identity used to sign in to the console in **server mode**; distinct from a university account. |
| University account (学校账号) | A campus card account registered in the console to authenticate with the university and book lectures. |
| Local mode (本机模式) | Default single-machine mode listening only on loopback and entering the **console** passwordlessly via a **launch link** (avoid "desktop / standard edition"). |
| Server mode (服务器模式) | Mode for trusted LAN or VPN deployment supporting remote listening and requiring **admin account** sign-in (avoid "remote / multi-user edition"). |
| Standalone release bundle (独立发布包) | Single per-platform archive containing the bundled runtime, used for manual extraction or install channels. |
| Build staging directory (构建暂存目录) | Temporary private workspace exclusive to one build for intermediate files and unverified output. |
| Build output directory (构建产物目录) | Verified local output location (`dist/`) used for testing, distribution, and release publication. |
| Source launch (源码运行) | Running the project from a source checkout for development, testing, and debugging. |
| Linux persistent deployment (Linux 常驻部署) | Running the installed binary on a Linux server under system service management (systemd) so it starts on boot. |
| Program directory (程序目录) | Directory containing the standalone executable, or a source checkout root with `pyproject.toml` (excluding installed package paths). A `data/` entry here locks **portable mode**. |
| Data directory (数据目录) | Directory chosen by **portable mode** or **installed mode** that holds one instance's local configuration, account database, state, and logs. |
| Portable mode (便携模式) | Data layout locked when `data/` exists in the **program directory**. Requires a regular writable directory; symlinks, directory junctions, and unwritable directories fail startup. |
| Installed mode (安装模式) | Data layout using `~/.seu-reserve` under the user's home directory when no `data/` exists in the **program directory** or when running from an installed Python package. |
| Application configuration (应用配置) | Instance-wide settings stored in `config.json`, distinct from per-account configuration. |
| Launch link (启动链接) | Terminal URL with a random token printed on **local mode** startup to establish a browser session without a password. |
| Portable directory (便携目录) | The `data/` path designated by **portable mode**, which becomes the **data directory** after passing regular-directory and writability checks. Independent of **local mode** vs **server mode**. |
| Recipient email (收信邮箱) | Per-account notification recipient address, distinct from the shared sender mailbox. |
| SMTP authorization code (SMTP 授权码) | Credential issued by the mail provider (also called an app-specific password) used to authenticate the shared sender mailbox. |
| Account sidebar (账号侧栏) | Fixed scrollable left panel in the console displaying account cards, with the selected account highlighted. |
| Account status bar (账号状态栏) | Top-right summary bar showing the selected account's progress, last query time, candidate count, alert state, and action buttons. |
| Configuration section (配置区域) | Form section in the console for editing the selected account's settings. |
| Run Log section (运行记录区域) | Console section displaying recent sanitized runtime events and submission outcomes for the account. |
| Activities section (活动区域) | Read-only console section showing the latest activity list snapshot. |
| My Activities section (我的活动区域) | Read-only console section showing the latest personal reservation snapshot. |
| API Responses section (接口响应区域) | Console section displaying the latest raw responses from the four university endpoints, expandable for inspection. |
| Run Log (运行记录) | Recent sanitized business event summaries stored in account local state and displayed in the console's Run Log section. |
| Diagnostic log (诊断日志) | Account-private structured troubleshooting log (`diagnostics.jsonl`) recording keepalive, prewarm, captcha fetch, submission receipt, and failure timing metrics; excluded from console UI, emails, and public outputs. |
| Process log (进程日志) | Managed worker stdout/stderr log (`runner.log`) for inspecting event streams and abnormal exits. |
| SMS verification modal (短信认证弹框) | Console dialog for requesting an SMS code, submitting the OTP, and viewing verification status. |
| Section jump links (区域直达链接) | Anchor links in the account status bar jumping to sections for the selected account. |

## Activities and Reservations

| Term | Meaning |
| --- | --- |
| Lecture / Activity (讲座／活动) | An event in the university system; "activity" also covers informal events such as salons. |
| Activity ID (活动 ID) | Unique identifier assigned by the university per event; identically named events may have different IDs. |
| Reservation (预约) | A seat registered for an account in an activity by the university system. |
| Submission receipt (提交回执) | Business-level response returned by the university for a reservation submission. |
| Reservation succeeded (预约成功) | Booking outcome confirmed when the submission receipt satisfies the university frontend's success condition. |
| Candidate lecture (候选讲座) | Currently bookable activity that passes the account's filters and time-conflict checks. |
| Time conflict (时间冲突) | Two activities whose time ranges overlap or touch back-to-back. |
| Valid reservation (有效已预约) | Valid formal lecture booking counted toward the reference goal, regardless of attendance check-in. |
| Reference goal (参考目标) | Display-only reservation count and category target; does not represent official university credit recognition. |
| Current reservation list (当前预约清单) | Active, unfinished bookings confirmed by the latest sync and successful submission receipts. |
| Receipt-confirmed reservation (回执确认的预约) | Booking fact confirmed by a successful submission receipt, used for display, deduplication, and conflict checks. |
| Salon (沙龙) | "SEU 咖啡间" series activities. |
| Test activity / ticket notice (测试活动／购票公告) | Test or announcement entries excluded from normal lecture candidates. |
| Violation restriction (违约禁约) | Account-level submission restriction imposed by the university for recent no-show violations, determined by the **submission receipt**; terminates the active **reservation task** (avoid "violation blacklist / temporary cooldown"). |
| Submission rate limit (提交限流) | Account-level frequency limit returned by the reservation submission endpoint, recorded separately without triggering backoff; unrelated to HTTP 429 or query threads (avoid "HTTP 429 limit / global rate limit"). |

## Timing and Tasks

| Term | Meaning |
| --- | --- |
| Reservation task (预约任务) | Background worker that continuously scans and attempts bookings once started until stopped by the user. |
| Booking window (预约时间窗) | Published opening time through closing time for booking an activity. |
| Opening time (预约开放时间) | Start of the booking window, denoted `T` in docs; distinct from the lecture's scheduled event time. |
| Opening gate (开放门槛) | Set of conditions determining whether the booking window has reached a submittable moment. |
| Reservation phase (预约阶段) | Regular, fast, and slow phases around opening time. Fast and slow phases apply only while pending targets (unstarted, candidate, or temporarily full) remain in that window; once all targets complete, the task returns to the regular phase. |
| Regular phase (普通期) | Normal polling phase (before `T−10s`, after `T+5m`, or with no known pending targets). |
| Fast phase (快抢期) | High-frequency phase around opening (`T−10s` to `T+10s`, active while pending targets remain). |
| Slow phase (慢抢期) | Moderately intensive follow-up phase after the fast phase (`T+10s` to `T+5m`, active while pending targets remain). |
| Booking-open flag (开始预约标记) | `SFKSYY` field in the university activity list; observed to lag opening by several minutes, so used only as a secondary signal. |
| Normal polling interval (正常轮询间隔) | Target interval between the starts of consecutive queries, measured from request dispatch. |
| Time-driven request (时间驱动请求) | University request initiated on a time cadence or round schedule. |
| Event-driven task (事件驱动任务) | Preparation work triggered by an event, such as submission session prewarm, My Activities refresh, or captcha preparation. |
| Connection keepalive (连接保活) | Periodic `HEAD` requests before opening time to keep each thread's HTTP connection reusable. |
| Submission session prewarm (提交会话预热) | Verifying a reusable connection for the main session upon entering the fast phase. |
| Opening hit rate (抢约命中率) | Share of available-seat opening attempts confirmed booked by the university; requires multiple live opening samples to evaluate. |

## Input Data and Authentication

| Term | Meaning |
| --- | --- |
| Activity list thread (活动列表线程) | Thread that queries visible activities and publishes the latest successful result. |
| Activity list snapshot (活动列表快照) | Result of one successful activity list query with its fetch timestamp. |
| My Activities list (我的活动列表) | Personal booking records returned by the university. |
| My Activities thread (我的活动线程) | Thread that queries My Activities on refresh events and runs pre-opening connection keepalive. |
| My Activities snapshot (我的活动快照) | Result of one successful My Activities query with its fetch timestamp. |
| My Activities refresh event (我的活动刷新事件) | Event that triggers a personal reservation sync. |
| Activity-list booking marker (活动列表预约标记) | `YY_WID` field in the activity list; a non-empty value indicates the user already holds a booking for that activity. |
| My Activities record (我的活动记录) | One personal booking entry in My Activities; a non-empty `HD_WID` indicates a recorded booking. |
| Display snapshot (展示快照) | Latest successful query result rendered in the console; may lag behind current university state. |
| Submission basis snapshot (提交依据快照) | My Activities result used for deduplication and conflict checks before submitting a new booking; must be successfully fetched under the current authentication generation. |
| Captcha thread (验证码线程) | Input thread that prepares and maintains reservation captchas. |
| Captcha replenishment (验证码补取) | Fetching and recognizing a fresh captcha when no usable captcha is currently available. |
| Scheduled captcha rotation (验证码定时换码) | Replacing an older captcha with a newly prepared one on a fixed refresh interval. |
| Captcha retry trigger (验证码重试触发) | Event that allows exhausted captcha preparation to retry. |
| Authentication generation (认证代次) | Version number of one login session and its derived input sessions; increments on re-authentication, invalidating older sessions and captchas. |
| Request not sent (未发出) | Failure during connection setup where the university definitely did not receive the request. |
| Outcome unknown (结果未知) | Request may have reached the university without yielding a conclusive receipt; retrying could duplicate submission. |
| Reservation captcha / prefetch (预约验证码／预取) | One-time image captcha used for submission; prefetching prepares it ahead of time. |
| Captcha snapshot (验证码快照) | One recognized reservation captcha together with its fetch timestamp. |
| University login session (学校登录态) | Server-side authenticated state for an account; distinct from whether a specific TCP/TLS connection is still usable. |
| Session-expired flag (登录态失效标记) | State indicating that the university account must re-authenticate. |

Always use "My Activities thread / list" rather than "history thread / list". "History" refers strictly to past records or Git history; older wording in historical acceptance logs reflects only the version at that time.
