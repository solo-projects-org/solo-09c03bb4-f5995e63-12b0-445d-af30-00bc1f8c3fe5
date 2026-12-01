"""Flask 应用：录入两版规则、选择一条新规则，求解并展示试跑结果。"""

import csv
import hashlib
import hmac
import io
import json

from flask import Flask, Response, render_template, request

try:  # 从仓库根目录以包导入（app.app）时走相对导入，避免与包名 app 冲突
    from .solver import (
        MAX_W,
        WEIGHTS,
        WEIGHT_LABELS,
        Rule,
        SolveResult,
        Ticket,
        _Branch,
        _branch_holds,
        solve,
    )
except ImportError:  # 从 app/ 目录直接运行（容器内 WORKDIR=/app、单元测试）
    from solver import (
        MAX_W,
        WEIGHTS,
        WEIGHT_LABELS,
        Rule,
        SolveResult,
        Ticket,
        _Branch,
        _branch_holds,
        solve,
    )

app = Flask(__name__)

CSV_HEADER = ["gross_kg", "tare_kg", "declared_net_kg"]

# ---------- 结果页快照（下载凭证） ----------
# /solve 渲染的结果页把“当次试跑”的两版规则、目标规则、样单与拒收分支原样
# 写入下载表单；/download 只依据这份快照复核，绝不会读取页面上后来被改动的
# 规则表单，也不依赖任何服务端状态（因此换标签页求解、重启服务都不影响）。
SNAPSHOT_FIELD = "snapshot"
SNAPSHOT_DIGEST_FIELD = "snapshot_digest"
SNAPSHOT_VERSION = 1
_BRANCH_TYPES = {"interval_high", "interval_low", "d_minus_n_gte", "n_minus_d_gte"}

# 结果页快照的完整性校验键。它不是安全边界（无登录/无敏感数据），
# 只用于尽早识别被改坏的下载表单并给出明确原因；真正的把关在 _gate_results。
SNAPSHOT_KEY = "weighbridge-ticket-sample-v1"

# ---------- 预置样例（README 中有对应说明） ----------
PRESETS = {
    "solvable": {
        "name": "样例 A（有解，可下载）",
        "old": [
            {"kind": "interval", "weight": "gross", "low": 1000, "high": 8000},
            {"kind": "interval", "weight": "tare", "low": 0, "high": 3000},
            {"kind": "diff", "max_diff": 500},
        ],
        "new": [
            {"kind": "interval", "weight": "actual_net", "low": 100, "high": 6000},
            {"kind": "interval", "weight": "declared_net", "low": 0, "high": 5000},
            {"kind": "diff", "max_diff": 200},
        ],
        "target": 3,
    },
    "unsolvable": {
        "name": "样例 B（无解，最小阻断集 2 项）",
        "old": [
            {"kind": "interval", "weight": "declared_net", "low": 100, "high": 200},
        ],
        "new": [
            {"kind": "interval", "weight": "actual_net", "low": 100, "high": 200},
            {"kind": "diff", "max_diff": 100000},
            {"kind": "diff", "max_diff": 100},
        ],
        "target": 3,
    },
}


def _parse_int(raw: str, field_name: str, errors: list[str]) -> int | None:
    raw = (raw or "").strip()
    if raw == "":
        errors.append(f"{field_name}不能为空")
        return None
    try:
        v = int(raw)
    except ValueError:
        errors.append(f"{field_name}必须是整数，收到：{raw}")
        return None
    if not (0 <= v <= MAX_W):
        errors.append(f"{field_name}必须在 0~{MAX_W} 之间")
    return v


def _parse_rule_rows(prefix: str, errors: list[str]) -> list[Rule]:
    """解析形如 old_0_kind / old_0_weight ... 的表单行。"""
    rules: list[Rule] = []
    idx = 0
    while f"{prefix}_{idx}_kind" in request.form:
        kind = request.form.get(f"{prefix}_{idx}_kind", "")
        if kind not in ("interval", "diff"):
            break
        rid = f"{prefix[0].upper()}{idx + 1}"   # O1.. / N1..
        if kind == "interval":
            weight = request.form.get(f"{prefix}_{idx}_weight", "")
            low = _parse_int(request.form.get(f"{prefix}_{idx}_low", ""),
                             f"{rid} 下限", errors)
            high = _parse_int(request.form.get(f"{prefix}_{idx}_high", ""),
                              f"{rid} 上限", errors)
            rule = Rule(rid=rid, kind="interval", weight=weight, low=low, high=high)
        else:
            max_diff = _parse_int(request.form.get(f"{prefix}_{idx}_max_diff", ""),
                                  f"{rid} 差值上限", errors)
            rule = Rule(rid=rid, kind="diff", max_diff=max_diff)
        err = rule.validate()
        if err:
            errors.append(err)
        else:
            rules.append(rule)
        idx += 1
    return rules


def ticket_to_csv(ticket: Ticket) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_HEADER)
    writer.writerow([ticket.gross, ticket.tare, ticket.declared_net])
    return buf.getvalue()


def _run_rules(rules: list[Rule], ticket: Ticket) -> list[dict]:
    results = []
    for r in rules:
        ok, msg = r.evaluate(ticket)
        results.append({"rule": r, "ok": ok, "msg": msg})
    return results


# ---------- 结果快照的序列化与签名 ----------
def _rule_to_dict(r: Rule) -> dict:
    return {
        "rid": r.rid, "kind": r.kind, "weight": r.weight,
        "low": r.low, "high": r.high, "max_diff": r.max_diff,
    }


def _rule_from_dict(d) -> Rule:
    if not isinstance(d, dict):
        raise ValueError("规则不是对象")
    for key in ("rid", "kind"):
        if not isinstance(d.get(key), str):
            raise ValueError(f"规则字段 {key} 非法")
    for key in ("low", "high", "max_diff"):
        if d.get(key) is not None and (
            not isinstance(d[key], int) or isinstance(d[key], bool)
        ):
            raise ValueError(f"规则字段 {key} 非法")
    if d.get("weight") is not None and not isinstance(d["weight"], str):
        raise ValueError("规则字段 weight 非法")
    rule = Rule(rid=d["rid"], kind=d["kind"], weight=d.get("weight"),
                low=d.get("low"), high=d.get("high", None),
                max_diff=d.get("max_diff"))
    err = rule.validate()
    if err:
        raise ValueError(err)
    return rule


def _branch_to_dict(b: _Branch) -> dict:
    return {
        "type": b.branch_type, "weight": b.weight, "low": b.low,
        "high": b.high, "max_diff": b.max_diff, "label": b.label,
    }


def _branch_from_dict(d) -> _Branch:
    if not isinstance(d, dict) or d.get("type") not in _BRANCH_TYPES:
        raise ValueError("拒收分支非法")
    for key in ("low", "high", "max_diff"):
        if d.get(key) is not None and (
            not isinstance(d[key], int) or isinstance(d[key], bool)
        ):
            raise ValueError("拒收分支字段非法")
    if d.get("weight") is not None and not isinstance(d["weight"], str):
        raise ValueError("拒收分支字段非法")
    return _Branch(branch_type=d["type"], weight=d.get("weight"),
                   low=d.get("low"), high=d.get("high"),
                   max_diff=d.get("max_diff"), label=str(d.get("label", "")))


def _ticket_from_dict(d) -> Ticket:
    if not isinstance(d, dict) or not all(
        isinstance(d.get(k), int) and not isinstance(d.get(k), bool)
        for k in ("gross", "tare", "declared_net")
    ):
        raise ValueError("样单字段非法")
    ticket = Ticket(gross=d["gross"], tare=d["tare"],
                    declared_net=d["declared_net"])
    err = ticket.validate_hard()
    if err:
        raise ValueError(err)
    return ticket


def _snapshot_payload(old_rules: list[Rule], new_rules: list[Rule],
                      target_id: str, ticket: Ticket, branch: _Branch) -> str:
    return json.dumps({
        "version": SNAPSHOT_VERSION,
        "old": [_rule_to_dict(r) for r in old_rules],
        "new": [_rule_to_dict(r) for r in new_rules],
        "target_id": target_id,
        "ticket": {"gross": ticket.gross, "tare": ticket.tare,
                   "declared_net": ticket.declared_net},
        "branch": _branch_to_dict(branch),
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sign(payload: str) -> str:
    return hmac.new(SNAPSHOT_KEY.encode("utf-8"), payload.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _gate_results(old_rules: list[Rule], new_rules: list[Rule],
                  target_id: str, ticket: Ticket) -> tuple[bool, str]:
    """下载闸门：旧版全过，新版除目标规则外全过，且目标规则确实退回。"""
    failed_old = [r.rid for r in old_rules if not r.evaluate(ticket)[0]]
    if failed_old:
        return False, f"旧版规则 {', '.join(failed_old)} 未通过"
    target = next((r for r in new_rules if r.rid == target_id), None)
    if target is None:
        return False, "快照中的目标规则不存在"
    if target.evaluate(ticket)[0]:
        return False, "目标规则未退回"
    failed_other = [r.rid for r in new_rules
                    if r.rid != target_id and not r.evaluate(ticket)[0]]
    if failed_other:
        return False, f"新版其余规则 {', '.join(failed_other)} 也退回了"
    return True, ""


def _result_context(old_rules: list[Rule], new_rules: list[Rule],
                    target_id: str, result: SolveResult, ticket: Ticket,
                    download_error: str | None = None) -> dict:
    old_run = _run_rules(old_rules, ticket)
    new_run = _run_rules(new_rules, ticket)
    allowed, _ = _gate_results(old_rules, new_rules, target_id, ticket)
    payload = _snapshot_payload(old_rules, new_rules, target_id, ticket,
                                result.branch)
    return {
        "presets": PRESETS, "loaded": None,
        "weight_choices": WEIGHTS, "weight_labels": WEIGHT_LABELS,
        "result": result, "ticket": ticket,
        "old_run": old_run, "new_run": new_run,
        "csv_text": ticket_to_csv(ticket),
        "download_allowed": allowed,
        "download_error": download_error,
        "snapshot": payload,
        "snapshot_digest": _sign(payload),
    }


@app.route("/", methods=["GET"])
def index():
    preset = request.args.get("preset", "")
    data = PRESETS.get(preset)
    return render_template("index.html", presets=PRESETS, loaded=data,
                           weight_choices=WEIGHTS,
                           weight_labels=WEIGHT_LABELS)


@app.route("/solve", methods=["POST"])
def do_solve():
    errors: list[str] = []
    old_rules = _parse_rule_rows("old", errors)
    new_rules = _parse_rule_rows("new", errors)
    target_id = request.form.get("target_id", "")

    if not new_rules:
        errors.append("新版至少需要一条规则")
    if target_id not in {r.rid for r in new_rules}:
        errors.append("请选择一条新规则作为目标规则")
    if errors:
        return render_template("index.html", presets=PRESETS, loaded=None,
                               weight_choices=WEIGHTS,
                               weight_labels=WEIGHT_LABELS, errors=errors), 400

    result = solve(old_rules, new_rules, target_id)

    if not result.solvable:
        return render_template(
            "index.html", presets=PRESETS, loaded=None,
            weight_choices=WEIGHTS, weight_labels=WEIGHT_LABELS,
            unsolvable=result,
        )

    ticket = result.ticket

    # 结果页只展示本次试跑的样单；下载表单内嵌同一份快照，与页面上的
    # 规则表单（用户之后可能继续编辑）完全隔离。
    return render_template("index.html",
                           **_result_context(old_rules, new_rules, target_id,
                                             result, ticket))


def _render_download_error(message: str, status: int, snapshot_ctx=None):
    """下载复核失败：能恢复原结果页时在原页展示原因，否则退回独立错误页。"""
    if snapshot_ctx is None:
        return render_template("error.html", message=message), status
    old_rules, new_rules, target_id, ticket, branch = snapshot_ctx
    target = next(r for r in new_rules if r.rid == target_id)
    result = SolveResult(True, ticket=ticket, branch=branch, target=target)
    ctx = _result_context(old_rules, new_rules, target_id, result, ticket,
                          download_error=message)
    return render_template("index.html", **ctx), status


@app.route("/download", methods=["POST"])
def download():
    """无状态下载：只复核结果页内嵌的那份快照，不读取规则表单。

    快照包含当次试跑的两版规则、目标规则、样单与拒收分支，因此无论用户之后
    是否改填规则、是否在别的标签页求解、服务是否重启，都只会下发该结果页
    展示的那一份 CSV（服务端不保存任何状态）。
    """
    raw = request.form.get(SNAPSHOT_FIELD, "")
    digest = request.form.get(SNAPSHOT_DIGEST_FIELD, "")
    if not raw or not digest:
        return _render_download_error(
            "下载参数无效：缺少结果页快照，请在结果页重新点击下载。", 400)
    if not hmac.compare_digest(_sign(raw), digest):
        return _render_download_error(
            "下载参数无效：结果页快照校验失败（内容不完整或被改动），"
            "请返回结果页重新点击下载。", 400)

    try:
        snap = json.loads(raw)
        if not isinstance(snap, dict) or snap.get("version") != SNAPSHOT_VERSION:
            raise ValueError("快照版本不受支持")
        old_rules = [_rule_from_dict(x) for x in snap["old"]]
        new_rules = [_rule_from_dict(x) for x in snap["new"]]
        target_id = snap["target_id"]
        if not isinstance(target_id, str):
            raise ValueError("目标规则非法")
        if target_id not in {r.rid for r in new_rules}:
            raise ValueError("目标规则不在当次试跑的新版规则中")
        ticket = _ticket_from_dict(snap["ticket"])
        branch = _branch_from_dict(snap["branch"])
    except (ValueError, KeyError, TypeError) as exc:
        return _render_download_error(
            f"下载参数无效：结果页快照无法解析（{exc}），请返回结果页重新点击下载。",
            400)

    # 复核 1：用当次试跑的两版规则逐条试跑 CSV 中的样单
    allowed, reason = _gate_results(old_rules, new_rules, target_id, ticket)
    if not allowed:
        return _render_download_error(
            f"复核失败：该样单不满足下载条件（{reason}），不提供文件。", 409,
            (old_rules, new_rules, target_id, ticket, branch))

    # 复核 2：样单必须确实触发快照中所记载的那个目标拒收分支
    if not _branch_holds(ticket, branch):
        return _render_download_error(
            "复核失败：样单未触发结果页记载的目标拒收分支，不提供文件。", 409,
            (old_rules, new_rules, target_id, ticket, branch))

    # 复核 3：独立再求解一次，确认该样单确实属于当次规则组合的求解结果
    # （不依赖服务端状态：同样的入参在任何进程里都得到同样的结论）。
    fresh = solve(old_rules, new_rules, target_id)
    if (not fresh.solvable or fresh.ticket != ticket
            or fresh.branch.branch_type != branch.branch_type):
        return _render_download_error(
            "复核失败：该样单与当次规则组合的求解结果不一致，不提供文件。", 409,
            (old_rules, new_rules, target_id, ticket, branch))

    csv_text = ticket_to_csv(ticket)
    return Response(
        csv_text,
        mimetype="text/csv",
        headers={
            "Content-Disposition":
                'attachment; filename="weighbridge_ticket_sample.csv"',
            "Content-Type": "text/csv; charset=utf-8",
        },
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
