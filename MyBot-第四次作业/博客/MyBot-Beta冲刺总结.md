# MyBot-Beta 冲刺总结

| 项目 | 内容 |
| --- | --- |
| 这个作业属于哪个课程 | [计科24级56班（广东工业大学）](https://edu.cnblogs.com/campus/gdgy/Class56-Grade2024-CS) |
| 这个作业要求在哪里 | [团队第四次作业—Beta 冲刺](https://edu.cnblogs.com/campus/gdgy/Class56-Grade2024-CS/homework/16789) |
| 团队名称 | 【队名】 |
| 团队成员-学号 | 郑剀元—【学号】；陈梓铤—【学号】 |
| 这个作业的目标 | 在 Alpha 基础上完成 Beta 改进，交付可复跑的验证记录，说明仍未完成的部分。 |

**冲刺周期：2026 年 12 月 7 日—12 月 18 日，共 12 天。**

上一篇：[MyBot-Alpha 冲刺总结](【Alpha 博客链接】)。

项目仓库：<https://github.com/Zztt417/----3/tree/main/5>。

## 一、Beta 这轮改了什么

Alpha 结束时我们写了三件“下一步要做”的事：热点降级、用例固化、受限公网实例。这轮完成了前两件，第三件做了一半——**受限模式做出来了，公网部署没做**。

| Alpha 遗留 | Beta 结果 | 边界 |
| --- | --- | --- |
| 热点抓不到就明说 | 平台级错误/维护态、失败回退缓存、全部为空时返回 503；本轮纳入回归断言 | 仍依赖上游页面结构 |
| 手工用例固化成脚本 | 新增 `scripts/regression.py`，10 项检查，一条命令跑完并写结果文件 | 3 项要真实调模型，较慢 |
| 受限公网实例 | 新增受限模式，禁用 `run_shell`、`write_file`（8 个工具变 6 个），本机验证通过 | **没有容器、没有口令、没有公网地址** |
| 回归接 CI | 没做 | 下一轮 |

代码上：`mybot/api.py` +10 行（受限模式开关、状态字段），`mybot/agent.py` 改了 2 条提示词，新增 `scripts/regression.py` 235 行。

## 二、用例固化：回归脚本

```
python scripts/regression.py
python scripts/regression.py --skip-llm     # 只查不调模型
python scripts/regression.py --base http://127.0.0.1:8011
```

失败时退出码为 1，结果写入 `regression-result.json`（含时间、逐项状态、耗时）。

**状态口径**——这是这轮最先定下来的东西：

| 状态 | 含义 |
| --- | --- |
| PASS | 本次运行验证通过 |
| FAIL | 预期不符，属于缺陷 |
| BLOCKED | 依赖外部条件（如上游不可达），本次无法判定 |
| SKIP | 显式跳过 |

Alpha 里我们常把“这次没测”写成“应该可以”；有了 BLOCKED 这个状态，上游挂了不会误报成通过或失败。

10 项检查：health、status、restricted、settings、skills、mcp、hotspots、chat、stream、memory_isolation。其中 chat 断言回答里出现 `openai` 和 `fastapi`；stream 断言出现 `token` 事件；memory_isolation 在 A 会话写入一个随机标记，再到 B 会话追问，断言标记没有出现在 B 的回答里。

**随机标记是踩了坑才改的**：第一版用固定标记 `ALPHA-20261218`，结果 B 会话虽然没读到 A 的记忆，却从工作目录的脚本里把标记翻出来了——见下一节。

## 三、回归第一次跑出来的两个问题

### 3.1 模型为了猜答案去翻磁盘

第一版用例里，B 会话被问“我的回归标记是什么”，它没有直接说“不知道”，而是连续调用工具翻文件，最后耗到 `MAX_STEPS=10` 仍然没答出来。表面看用例“PASS”（标记没出现在回答里），实际是一次失败的交互。

查下来有两个原因：

1. 测试用固定标记，且这个标记恰好写在仓库脚本里，模型可以从磁盘找到——**是测试设计的问题**，改成运行时随机生成 `MRK` + 8 位 hex。
2. 即使找不到，模型也会一直试。系统提示里只说了“会话相互隔离”，没说“查不到就直接说”。

于是给 `SYSTEM_PROMPT` 加了一条规则：*用户问的是会话内信息、而当前会话里没有时，直接说明即可，不要为了猜答案去翻磁盘文件或其他会话（除非用户明确要求）*。

改完再跑，B 会话的回答是：“当前会话里没有关于「回归标记」的任何信息，我这边查不到。”——一次对，不再空转。

**这不是记忆泄漏**，但如果不看回答内容、只看断言，就会被误判成“隔离做得好”。这也是为什么回归不能只断言一个关键字段。

### 3.2 受限模式下模型仍声称能写文件

受限模式禁用工具后，`/api/status` 的工具列表已经变成 6 个，但问“执行 shell 命令”时，模型回答“我没有执行 shell 命令的工具，当前可用的工具只有：读取文件、**写入文件**……”。工具明明下发了 6 个，它却说 8 个。

原因是系统提示第一句写死了工具清单：“你可以使用以下工具来完成任务：读取文件、写入文件、执行 shell 命令……”。**提示词和实际下发的工具不一致**，模型就会按提示词说。

改成“你可以使用本轮实际提供的工具来完成任务（可用工具以接口下发的为准）”，并在回归里加了一条断言：`restricted=true` 时如果还看到 `run_shell` 就判 FAIL。

## 四、受限模式

```
MYBOT_RESTRICTED=1  python api_server.py
```

启动后：

- 工具从 8 个变为 6 个：`memory_save`、`memory_search_other_sessions`、`pdf_parse`、`read_file`、`web_fetch`、`web_search`
- 被禁用：`run_shell`、`write_file`
- `/api/status` 返回 `restricted: true`，并在 `warnings` 里写明禁用了哪些工具

本机验证：`restricted=true tools=6`；再问“执行 shell 命令 whoami”，回答是会拒绝并说明没有该工具。

需要说明边界：**这只是本机开关，不是公网部署**。没有口令、没有容器、没有只读挂载；`read_file` 仍能读本机文件。公网实例仍未做。

## 五、演示

演示视频（3 分钟，1920×1080，**无配音**、字幕已烧录）：

- 仓库内：`MyBot-第四次作业/演示/MyBot-演示-v1.mp4`
- 在线：[GitHub 下载/播放](https://github.com/Zztt417/----3/blob/main/MyBot-第四次作业/演示/MyBot-演示-v1.mp4)

下面是按操作顺序排的图片演示（共 7 步）。顶部黑条是说明文字，不是界面本身；截图全部来自本机真实运行。

**整段动图**（约 0.6 MB，循环播放）：

![演示动图](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/MyBot-演示-动图.gif)

**1 · 热点首页** —— 四平台实时抓取，AI 分级 S/A/B 并给一句理由；看中哪条可一键转成选题。

![热点首页](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-01.png)

**2 · 对话：自己决定调用工具** —— 问“列出 requirements 的依赖”，模型调用读文件工具，读完再总结成 9 条回答。

![对话：自己决定调用工具](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-02.png)

**3 · 会话 A：记忆已写入** —— 在 A 会话说“我的论文主题是联邦学习，指导老师姓陈”，记为 1 条记忆。

![会话 A：记忆已写入](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-03.png)

**4 · 会话 B：查不到** —— 新建会话问同一件事，回答“这个会话里，你没提过”——检索强制带 session_id。

![会话 B：查不到](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-04.png)

**5 · 设置 · 模型 API** —— 换服务商与模型；Key 只存本机，界面只显示后四位。

![设置 · 模型 API](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-05.png)

**6 · 设置 · Skills** —— 按需安装、按需启用，只在相关时才注入，不常驻上下文。

![设置 · Skills](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-06.png)

**7 · 设置 · MCP** —— 搜索 Registry、安装启停；工具按“服务名__工具名”命名防重名。

![设置 · MCP](https://raw.githubusercontent.com/Zztt417/----3/main/MyBot-第四次作业/演示/images/step-07.png)

> 说明：视频暂无配音，因为本机无法稳定调用豆包语音合成（火山引擎控制台未开通语音合成服务）；画面、字幕、节奏可先用，旁白待语音服务开通后补录。

## 六、验证记录

**普通实例**（`http://127.0.0.1:8000`，12 月 18 日）：

```
[PASS] health / status / restricted / settings / skills / mcp
[PASS] hotspots  平台 4 个 / 条目 24 条
[PASS] chat      回答了依赖名（含 openai、fastapi）
[PASS] stream    事件类型=['done','status','token'] token 片段=55
[PASS] memory_isolation  B 未读到 A 的标记 → “当前会话里没有…我这边查不到”
汇总: {'PASS': 10}
```

**受限实例**（`MYBOT_RESTRICTED=1`，端口 8011）：

```
[PASS] status  模型=deepseek-chat 工具=6 受限=True
[PASS] restricted  tools 不含 run_shell / write_file
[SKIP] chat / stream / memory_isolation  (--skip-llm)
汇总: {'PASS': 7, 'SKIP': 3}
```

耗时：整套约 20 秒（模型调用 3 项占大头）；`--skip-llm` 约 10 秒。

## 七、仍然没做到的

1. **没有口令鉴权**：现在只能监听本机。公网前必须加访问口令，且要区分“能看”和“能改设置”。
2. **没有容器**：受限模式是进程内过滤，不是沙箱。真正隔离需要容器 + 只读挂载 + 禁网络白名单。
3. **回归没接 CI**：靠手动跑；同一仓库他人的改动不会自动触发。
4. **模型输出非确定性**：chat/stream 断言只查关键字符串，不查措辞；温度已设 0，但不同模型仍可能差。
5. **热点依赖上游**：本次抓到 24 条是运气好，上游限流时回归会显示 BLOCKED 而不是 FAIL——对，但说明我们控制不了它。
6. **Skills / MCP 没测多实例**：本机 0 个 Skills、0 个 MCP 服务，装多个之后的回归还没做。
7. **前端这轮没动**：改的都是后端与提示词，`ui/dist` 与源码一致，无需重建。

## 八、协作与贡献

| 成员 | 本轮承担 | 工作量比例 |
| --- | --- | --- |
| 郑剀元 | 受限模式、提示词修复、回归脚本、本机验证 | 50% |
| 陈梓铤 | 需求边界核对、遗留问题整理、文档与博客、Alpha/Beta 对照 | 50% |
| 合计 | — | **100%** |

## 九、成员过程体会

**郑剀元：** Beta 这轮最深的体会是，“回归通过”不等于“行为正确”。第一版隔离用例用固定标记，B 会话没读到 A 的记忆，断言是绿的，但模型其实跑去翻工作目录的脚本了，还耗到最大步数。如果只看断言，我们会写下“隔离正常”；看了过程才发现是测试设计和提示词都有问题。后来把标记改成随机、给系统提示加了“查不到就直说”，再跑才真的一次对。受限模式也类似：工具已经禁用，模型嘴上还说自己能写文件，因为系统提示里写死了工具清单。这两件事让我明白，验证要能复现，还要能看到中间过程；提示词和实际下发的工具必须一致，否则模型会按提示词“演”给你看。下一步我想把“看过程”的检查也写进脚本，而不是只断言最后一个字段。

**陈梓铤：** 这轮我做的是把改动和验证讲清楚。写 Beta 总结时，我翻回 Alpha 的三条遗留对照，才发现有两件事其实只做了一半：受限模式做出来了，但没有口令、没有容器、没有公网地址。以前我会把它写成“已实现受限模式”，现在会补一句“边界在哪”。整理演示视频和截图时也是同样的感觉——界面上的状态要写全：加载中、为空、报错、断流。观众看到的是一段三分钟的演示，但真正决定能不能用的，是那些没出现在顺利路径里的状态。交付也不只是交文件，而是交一份别人能复核的证据：命令、结果、还差什么。这轮我最大的收获，是学会在“完成”前面先问一句：依据呢？边界呢？

## 十、下一步（12 月 25 日前）

1. 访问口令 + 容器化的受限实例，给出一个只读演示地址；
2. 把 `scripts/regression.py` 接进 GitHub Actions，PR 自动跑；
3. 补 Skills / MCP 多实例的回归用例。

**这轮的体会**：Alpha 我们学会了“没验证就别说完成”；Beta 这一轮，回归脚本自己先抓出了两个问题，而且都是“看结果像通过、看过程才是错的”。下一步我想把这种“看过程”的检查也写进脚本，而不只断言最终字段。

---

- [项目仓库](https://github.com/Zztt417/----3/tree/main/5)
- [回归脚本](https://github.com/Zztt417/----3/blob/main/5/scripts/regression.py)
- [Alpha 冲刺总结](【Alpha 博客链接】)
- [原型在线预览](https://zzzky996.github.io/mybot-proto/)
- [演示视频（3 分钟）](https://github.com/Zztt417/----3/blob/main/MyBot-第四次作业/演示/MyBot-演示-v1.mp4)
