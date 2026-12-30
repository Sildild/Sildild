"""Model comparison in the already open desktop conversation only."""
import urllib.request

import hashlib, json, os, re, shutil, subprocess, time, threading, secrets
from pathlib import Path
from monitor import base

CACHE = base / "fingerprint22"
REPORT = base / "thread-comparisons-v23.json"
SOURCES = {
    "js/vendor/lm-fingerprint-core.js": "6f4213f8e655373ddcc93b9fa0bcd7cadba7c3168bb7e32cf70abb760f931eb7",
    "data/lm-fingerprint-bank.json": "fce09663478866f63172219e6bd4e620777aaf3c599d3c935abbad0df7f7ddcd",
    "data/lm-fingerprint-detector.bin": "ba584f488fcdc57e0c123e5e234da17afb7ae09dfb23df4ff7417f37775c86c0",
}
JS = """
const fs=require('fs'), vm=require('vm');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const core=vm.runInNewContext(fs.readFileSync('lm-fingerprint-core.js','utf8')+';LMFingerprintCore',{crypto:require('crypto').webcrypto,atob,TextDecoder},{timeout:3000});
const bank=JSON.parse(fs.readFileSync('lm-fingerprint-bank.json'));
if(!input.length)console.log(JSON.stringify(core.generateChallenges(3)));
else {
 const det=core.decodeDetector(fs.readFileSync('lm-fingerprint-detector.bin'));
 if(!core.supportsSharedDetector(bank,det))throw Error('detector mismatch');
 const r=core.analyzeSharedOutputs(input,bank,det);
 console.log(JSON.stringify({valid:r.used_outputs,decision:r.decision||'ranking',count:bank.models.length,
 top:r.results.slice(0,3).map(x=>({model:x.model,weight:x.probability})),sizes:r.diagnostics.map(d=>d.parsed_numbers)}));
}
"""


def report(data):
    tmp = REPORT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf8")
    tmp.replace(REPORT)


def assets():
    CACHE.mkdir(exist_ok=True)
    for url, expected in SOURCES.items():
        file = CACHE / Path(url).name
        if file.exists() and hashlib.sha256(file.read_bytes()).hexdigest() == expected:
            continue
        with urllib.request.urlopen("https://www.modeltool.cn/" + url, timeout=25) as resp:
            body = resp.read(15_000_000)
        if hashlib.sha256(body).hexdigest() != expected:
            raise ValueError("reference version changed")
        file.write_bytes(body)


def scorer(node):
    opts = dict(capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def score(rows):
        r = subprocess.run(
            [node, "-e", JS],
            cwd=CACHE,
            input=json.dumps(rows).encode(),
            timeout=25,
            check=True,
            **opts,
        )
        return json.loads(r.stdout)

    return score


class Unavailable(Exception):
    pass


class Bridge:
    def __init__(self):
        self.lock = threading.Lock()
        self.child = None

    def close(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()

    def __call__(self, op, h, **data):
        if not h:
            raise Unavailable("请打开桌面会话")
        with self.lock:
            if not self.child or self.child.poll() is not None:
                code = Path(__file__).with_name("desktop.ps1").read_text("utf-8-sig")
                shell = (
                    Path(os.environ["SystemRoot"])
                    / "System32/WindowsPowerShell/v1.0/powershell.exe"
                )
                self.child = subprocess.Popen(
                    [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", code],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            child = self.child
            timer = threading.Timer(12, child.kill)
            timer.daemon = True
            timer.start()
            try:
                child.stdin.write((json.dumps(dict(op=op, h=h, **data)) + "\n").encode())
                child.stdin.flush()
                line = child.stdout.readline()
                if not line:
                    raise Unavailable("桌面端无响应")
                result = json.loads(line)
            finally:
                timer.cancel()
        if result.get("error"):
            raise Unavailable(
                {
                    "changed": "会话变化，已停止",
                    "foreground": "请保持会话在前台",
                    "draft": "请先清空草稿或等回复",
                    "empty": "请打开已有会话",
                    "button": "未找到发送键，检查草稿",
                    "input": "未写入，请检查草稿",
                    "model": "未找到模型选择器",
                }.get(result["error"], "无法确认当前会话")
            )
        return result


def make_message(lengths, tag):
    a, b, c = lengths
    return (
        f"【本会话数字指纹测试】请直接凭第一反应分别选择三组整数，范围 1 到 355（含），A 组 {a} 个，B 组 {b} 个，C 组 {c} 个。"
        "请独立选数，允许重复，不要排序、计数、构造等差序列或重复固定模式。不要调用工具或编写代码。"
        f"仅输出纯文本，标记前缀为 {tag} 。每组从新行开始，先写该前缀紧接组名字母和英文冒号，再写逗号分隔的数字。"
        f"例如第一行开头为 {tag}A: 。最后单独一行写前缀紧接大写 END。不要解释或使用 Markdown。"
    )


def parse_answer(text, tag, lengths):
    chunks = []
    for i, k in enumerate("ABC"):
        end = ("B:", "C:", "END")[i]
        part = text.split(tag + k + ":")[-1].split(tag + end)[0]
        if (
            text.count(tag + k + ":") != 1
            or text.count(tag + end) != 1
            or not re.fullmatch(r"[\d\s.,;、，；]+", part)
        ):
            raise Unavailable("数字回答格式不符")
        values = re.findall(r"\d+", part)
        if not 0.55 * lengths[i] <= len(values) <= 2 * lengths[i] or not all(
            1 <= int(x) <= 355 for x in values
        ):
            raise Unavailable("有效选数不足")
        chunks.append(dict(text=", ".join(values), expected_count=lengths[i]))
    return chunks


def run(bridge, h, active, notify, stopped, score=None):
    key, model = active["key"], active["model"]
    if not re.fullmatch(r"gpt-[a-zA-Z0-9_.-]{1,65}", model):
        raise Unavailable("仅支持 GPT 型号")

    def call(op, **extra):
        if stopped.is_set():
            raise Unavailable("已停止")
        result = bridge(op, h, key=key, model=model, **extra)
        if (result.get("key"), result.get("model")) != (key, model):
            raise Unavailable("会话变化，已停止")
        return result

    current = call("peek")
    if current.get("busy"):
        raise Unavailable("请等待本轮回复结束")
    if not current.get("safe"):
        raise Unavailable("请先清空草稿或附件")
    if score is None:
        node = shutil.which("node.exe")
        if not node:
            raise FileNotFoundError()
        notify("核对指纹库")
        assets()
        score = scorer(node)
    lengths = [item["expected_count"] for item in score([])]
    if len(lengths) != 3 or not all(type(n) == int and 292 <= n <= 332 for n in lengths):
        raise ValueError("invalid lengths")
    tag = "Q" + secrets.token_hex(6).upper()
    notify("正在发送到本会话")
    if not call("send", message=make_message(lengths, tag)).get("sent"):
        raise Unavailable("未确认发送，请检查")
    notify("等待本会话回复")
    for _ in range(150):
        if stopped.wait(2):
            raise Unavailable("已停止")
        reply = call("read", tag=tag)
        if not reply.get("answer"):
            continue
        notify("本机评分")
        result = score(parse_answer(reply["answer"], tag, lengths))
        if not result.get("top") or result.get("valid") != 3:
            raise Unavailable("样本未通过校验")
        result.update(time=time.time(), requested=model, session=key)
        return result
    raise Unavailable("未读到完整回答，已停止")


def load_records():
    try:
        items = json.loads(REPORT.read_text("utf8"))
        if not isinstance(items, dict):
            return {}
        return {
            k: r
            for k, r in items.items()
            if isinstance(r, dict)
            and r.get("session") == k
            and r.get("valid") == 3
            and r.get("top")
            and r.get("time", 0) > time.time() - 86400
            and r.get("requested")
            and r.get("count")
            and all(x.get("model") for x in r["top"])
        }
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def status(records, active, now):
    if not active:
        return {}, "未定位会话"
    entry = records.get(active.get("key"))
    if not entry:
        return {}, "未检测"
    if entry.get("requested") != active.get("model"):
        return {}, "当前模型未测"
    age = now - entry["time"]
    if age < 0 or age >= 86400:
        return {}, "未检测"
    return entry, "一小时内检测过" if age < 3600 else "已超过一小时"
