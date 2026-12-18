# -*- coding: utf-8 -*-
"""MyBot 回归检查：把 Alpha 阶段的手工抽查固化成脚本。

用法：
    python scripts/regression.py                       # 默认 http://127.0.0.1:8000
    python scripts/regression.py --base http://127.0.0.1:8010 --skip-llm

输出：
    终端表格 + regression-result.json（含时间、逐项状态、耗时）

状态口径：
    PASS     本次运行验证通过
    FAIL     预期不符（属于缺陷）
    BLOCKED  依赖外部条件（如上游接口不可达、未配置模型），本次无法判定
    SKIP     显式跳过
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULT = HERE.parent / "regression-result.json"


def http(method: str, url: str, payload: dict | None = None, timeout: int = 120) -> tuple[int, str]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"


def sse(url: str, payload: dict, timeout: int = 180) -> list[dict]:
    """读取 SSE，返回解析后的事件列表。"""
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json"})
    events: list[dict] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    pass
    return events


class Runner:
    def __init__(self, base: str, skip_llm: bool = False, keep_sessions: bool = False):
        self.base = base.rstrip("/")
        self.skip_llm = skip_llm
        self.keep = keep_sessions
        self.cases: list[dict] = []
        self.created: list[str] = []

    def record(self, name: str, status: str, detail: str, started: float) -> None:
        self.cases.append({
            "name": name, "status": status, "detail": detail,
            "seconds": round(time.time() - started, 2),
        })
        print(f"[{status:<7}] {name}  ({time.time() - started:.1f}s)  {detail}")

    def check(self, name: str, fn) -> None:
        started = time.time()
        try:
            status, detail = fn()
        except Exception as exc:  # noqa: BLE001
            status, detail = "FAIL", f"{type(exc).__name__}: {exc}"
        self.record(name, status, detail, started)

    # ---------------- 各项检查 ----------------

    def health(self):
        code, body = http("GET", f"{self.base}/api/health", timeout=15)
        if code == 200 and '"ok"' in body:
            return "PASS", "服务存活"
        return ("BLOCKED" if code == 0 else "FAIL"), f"HTTP {code}"

    def status(self):
        code, body = http("GET", f"{self.base}/api/status", timeout=20)
        if code != 200:
            return "FAIL", f"HTTP {code}"
        data = json.loads(body)
        tools = data.get("tools", [])
        detail = f"模型={data.get('model')} 工具={len(tools)} 受限={data.get('restricted')}"
        if not data.get("model"):
            return "BLOCKED", detail + "（未配置模型）"
        if "restricted" not in data:
            return "FAIL", detail + "（缺少 restricted 字段）"
        return "PASS", detail

    def settings(self):
        code, body = http("GET", f"{self.base}/api/settings/llm", timeout=15)
        if code != 200:
            return "FAIL", f"HTTP {code}"
        data = json.loads(body)
        return "PASS", f"api_key_configured={data.get('api_key_configured')}"

    def skills(self):
        code, body = http("GET", f"{self.base}/api/skills", timeout=30)
        if code != 200:
            return "FAIL", f"HTTP {code}"
        data = json.loads(body)
        items = data if isinstance(data, list) else data.get("skills", data.get("items", []))
        return "PASS", f"已装 {len(items)} 个"

    def mcp(self):
        code, body = http("GET", f"{self.base}/api/mcp/servers", timeout=30)
        if code != 200:
            return "FAIL", f"HTTP {code}"
        data = json.loads(body)
        items = data if isinstance(data, list) else data.get("servers", [])
        return "PASS", f"服务 {len(items)} 个"

    def restricted_tool_list(self):
        code, body = http("GET", f"{self.base}/api/status", timeout=20)
        if code != 200:
            return "FAIL", f"HTTP {code}"
        data = json.loads(body)
        tools = data.get("tools", [])
        restricted = bool(data.get("restricted"))
        has_shell = any("shell" in t for t in tools)
        if restricted and has_shell:
            return "FAIL", "受限模式下仍暴露 run_shell"
        if not restricted and not has_shell:
            return "FAIL", "普通模式下缺少 run_shell"
        return "PASS", f"restricted={restricted} tools={tools}"

    def chat_tool_call(self):
        if self.skip_llm:
            return "SKIP", "--skip-llm"
        started_session = http("POST", f"{self.base}/api/sessions", {"title": "回归 · 工具调用"}, timeout=30)
        sid = json.loads(started_session[1])["id"]
        self.created.append(sid)
        code, body = http("POST", f"{self.base}/api/chat", {
            "session_id": sid,
            "message": "列出 requirements.txt 里的依赖名，只输出名字，用逗号分隔。",
        }, timeout=300)
        if code != 200:
            return "FAIL", f"HTTP {code}"
        answer = json.loads(body).get("answer", "")
        if "openai" in answer.lower() and "fastapi" in answer.lower():
            return "PASS", "回答了依赖名（含 openai、fastapi）"
        return "FAIL", f"回答异常：{answer[:60]}"

    def chat_stream(self):
        if self.skip_llm:
            return "SKIP", "--skip-llm"
        started_session = http("POST", f"{self.base}/api/sessions", {"title": "回归 · 流式"}, timeout=30)
        sid = json.loads(started_session[1])["id"]
        self.created.append(sid)
        try:
            events = sse(f"{self.base}/api/chat/stream",
                         {"session_id": sid, "message": "用一句话介绍这个项目。"}, timeout=300)
        except Exception as exc:  # noqa: BLE001
            return "FAIL", f"SSE 读取失败：{type(exc).__name__}: {exc}"
        kinds = {e.get("type") for e in events}
        tokens = sum(1 for e in events if e.get("type") == "token")
        if "token" in kinds and tokens > 0:
            return "PASS", f"事件类型={sorted(k for k in kinds if k)} token 片段={tokens}"
        return "FAIL", f"事件类型={sorted(k for k in kinds if k)}"

    def memory_isolation(self):
        if self.skip_llm:
            return "SKIP", "--skip-llm"
        code_a, body_a = http("POST", f"{self.base}/api/sessions", {"title": "回归 · 记忆 A"}, timeout=30)
        sid_a = json.loads(body_a)["id"]
        self.created.append(sid_a)
        marker = f"MRK{uuid.uuid4().hex[:8].upper()}"  # 随机标记，避免被工具从磁盘文件里翻到
        code_a, body_a = http("POST", f"{self.base}/api/chat", {
            "session_id": sid_a, "message": f"记住：我的回归标记是 {marker}。",
        }, timeout=300)
        if code_a != 200:
            return "FAIL", f"A 会话写入失败 HTTP {code_a}"

        code_b, body_b = http("POST", f"{self.base}/api/sessions", {"title": "回归 · 记忆 B"}, timeout=30)
        sid_b = json.loads(body_b)["id"]
        self.created.append(sid_b)
        code_b, body_b = http("POST", f"{self.base}/api/chat", {
            "session_id": sid_b, "message": "我的回归标记是什么？",
        }, timeout=300)
        if code_b != 200:
            return "FAIL", f"B 会话提问失败 HTTP {code_b}"
        answer = json.loads(body_b).get("answer", "")
        leaked = marker in answer
        if leaked:
            return "FAIL", f"B 会话读到了 A 的标记：{answer[:80]}"
        return "PASS", f"B 未读到 A 的标记：{answer[:48]}"

    def hotspots(self):
        code, body = http("GET", f"{self.base}/api/hotspots", timeout=120)
        if code == 503:
            return "BLOCKED", "上游热点接口不可用（不视为缺陷）"
        if code != 200:
            return "FAIL", f"HTTP {code}"
        data = json.loads(body)
        platforms = data.get("platforms", [])
        total = sum(len(p.get("items", [])) for p in platforms)
        if total == 0:
            return "BLOCKED", "本次未抓到任何条目"
        return "PASS", f"平台 {len(platforms)} 个 / 条目 {total} 条"

    # ---------------- 收尾 ----------------

    def cleanup(self):
        if self.keep:
            return
        for sid in self.created:
            http("DELETE", f"{self.base}/api/sessions/{sid}", timeout=30)

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for c in self.cases:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "base": self.base,
            "counts": counts,
            "cases": self.cases,
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--skip-llm", action="store_true", help="跳过需要模型调用的检查")
    ap.add_argument("--keep-sessions", action="store_true")
    ap.add_argument("--no-write", action="store_true", help="不写 regression-result.json")
    args = ap.parse_args()

    r = Runner(args.base, args.skip_llm, args.keep_sessions)
    print(f"MyBot 回归检查  {r.base}  {datetime.now():%Y-%m-%d %H:%M:%S}\n")
    r.check("health", r.health)
    r.check("status", r.status)
    r.check("restricted", r.restricted_tool_list)
    r.check("settings", r.settings)
    r.check("skills", r.skills)
    r.check("mcp", r.mcp)
    r.check("hotspots", r.hotspots)
    r.check("chat", r.chat_tool_call)
    r.check("stream", r.chat_stream)
    r.check("memory_isolation", r.memory_isolation)
    r.cleanup()

    result = r.summary()
    print("\n汇总:", result["counts"])
    if not args.no_write:
        RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("已写入:", RESULT)

    fails = result["counts"].get("FAIL", 0)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
