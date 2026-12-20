# -*- coding: utf-8 -*-
"""
IO / 报警表生成核心逻辑。

    alarm.h    -> ErrorCode_App.csv
    iodefine.h -> InputDefine.csv / OutputDefine.csv

所有输出均为 GBK(gb18030) 编码、CRLF 换行，与参考表保持一致。
"""
import ast
import csv
import io
import json
import os
import re
import unicodedata

CSV_ENCODING = "gb18030"
EOL = "\r\n"

ALARM_BASE = 390      # 报警字起始 Modbus 地址，每个报警字 2 个寄存器
INPUT_BASE = 310      # 输入区起始地址
OUTPUT_BASE = 1020    # 输出区起始地址
CARD_STRIDE = 8       # 脉冲型：每张扩展卡占 8 个寄存器（310 -> 318）
MAX_IO_ROWS = 4096    # 单张 IO 表的行数上限，防止头文件笔误生成超大表

# 公司脉冲运动控制卡规格（来源：自产产品选型表 20260811）
BUILTIN_CARD_SPECS = {
    # G 系列（最高 200kHz）
    "HMC-G03": dict(series="G", axes=3, in_main=20, out_main=20),
    "HMC-G05": dict(series="G", axes=5, in_main=20, out_main=16),
    "HMC-G06": dict(series="G", axes=6, in_main=30, out_main=32),
    "HMC-G08": dict(series="G", axes=8, in_main=24, out_main=24),
    "HMC-G12": dict(series="G", axes=12, in_main=26, out_main=26),
    # P 系列（最高 4MHz）
    "HMC-P08": dict(series="P", axes=8, in_main=24, out_main=24),
    "HMC-P16": dict(series="P", axes=16, in_main=60, out_main=30),
    # E 系列 / 简易卡
    "HMC-T02": dict(series="E", axes=2, in_main=16, out_main=16),
    "HMC-EP04": dict(series="E", axes=4, in_main=7, out_main=7),
    "HMC-EP06": dict(series="E", axes=6, in_main=18, out_main=16),
    "HMC-C04": dict(series="E", axes=4, in_main=8, out_main=8),
    "HMC-E06": dict(series="E", axes=6, in_main=16, out_main=16),
    "HMC-E08": dict(series="E", axes=8, in_main=25, out_main=19),
}

# 脉冲卡专用扩展卡（每张卡的点数）
PULSE_EXPANSION_SPECS = {
    "HEC-DX-32": dict(in_per_card=32, out_per_card=0),
    "HEC-DY-32": dict(in_per_card=0, out_per_card=32),
    "HEC-DXY-16": dict(in_per_card=16, out_per_card=16),
}

# 运行期型号表：以出厂配置为默认，可被用户新增/修改
PULSE_CARD_SPECS = {name: dict(spec) for name, spec in BUILTIN_CARD_SPECS.items()}

CARD_CONFIG_PATH = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "io_alarm_tool", "card_models.json")


def normalize_card_spec(name, spec):
    """校验并规范化型号参数。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("型号名称不能为空")
    try:
        axes = int(spec.get("axes", 0))
        in_main = int(spec.get("in_main", 0))
        out_main = int(spec.get("out_main", 0))
    except (TypeError, ValueError):
        raise ValueError("轴数和主卡点数必须是整数")
    if not 0 <= axes <= 64:
        raise ValueError("轴数需在 0~64 之间")
    if not 0 <= in_main <= 128:
        raise ValueError("主卡输入需在 0~128 之间")
    if not 0 <= out_main <= 128:
        raise ValueError("主卡输出需在 0~128 之间")
    series = str(spec.get("series") or "自定义")
    return dict(series=series, axes=axes, in_main=in_main, out_main=out_main)


def card_spec_status(name):
    """返回 内置 / 已修改 / 自定义。"""
    if name not in PULSE_CARD_SPECS:
        return ""
    if name not in BUILTIN_CARD_SPECS:
        return "自定义"
    if PULSE_CARD_SPECS[name] != BUILTIN_CARD_SPECS[name]:
        return "已修改"
    return "内置"


def load_card_specs(path=None):
    """加载用户自定义/修改过的型号；出厂配置始终保留。"""
    path = path or CARD_CONFIG_PATH
    PULSE_CARD_SPECS.clear()
    PULSE_CARD_SPECS.update({k: dict(v) for k, v in BUILTIN_CARD_SPECS.items()})
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return False
    loaded = False
    for name, spec in (data.get("models") or {}).items():
        try:
            PULSE_CARD_SPECS[name] = normalize_card_spec(name, spec)
            loaded = True
        except (TypeError, ValueError):
            continue
    return loaded


def save_card_specs(path=None):
    """只保存与出厂配置不同或自定义的型号。"""
    path = path or CARD_CONFIG_PATH
    overrides = {name: dict(spec) for name, spec in PULSE_CARD_SPECS.items()
                 if BUILTIN_CARD_SPECS.get(name) != spec}
    try:
        if not overrides:
            if os.path.isfile(path):
                os.remove(path)
            return True
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "models": overrides}, handle,
                      ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


def reset_card_specs(path=None):
    """恢复出厂：保留内置型号，删除所有自定义/修改。"""
    path = path or CARD_CONFIG_PATH
    PULSE_CARD_SPECS.clear()
    PULSE_CARD_SPECS.update({k: dict(v) for k, v in BUILTIN_CARD_SPECS.items()})
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass

def pulse_card_models():
    """按 G/P/E 系列顺序返回可选卡型号。"""
    order = {"G": 0, "P": 1, "E": 2}
    return sorted(PULSE_CARD_SPECS,
                  key=lambda model: (order.get(PULSE_CARD_SPECS[model]["series"], 9),
                                     model))


RE_CARD_MODEL = re.compile(r"\bHMC[-_ ]?(EP|E|G|P|T|C)\s*0?(\d{1,2})\b", re.I)


def detect_card_model(*texts):
    """从工程路径/配置文本中识别脉冲卡型号（如 HMC-P16-V20、HMC-EP06）。"""
    for text in texts:
        if not text:
            continue
        for match in RE_CARD_MODEL.finditer(text):
            key = f"HMC-{match.group(1).upper()}{int(match.group(2)):02d}"
            if key in PULSE_CARD_SPECS:
                return key
        # 兼容用户自定义型号名（按完整名称匹配）
        for key in sorted(PULSE_CARD_SPECS, key=len, reverse=True):
            pattern = rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])"
            if re.search(pattern, text, re.I):
                return key
    return None

ALARM_HEADER = ["Key", "Description", "Address", "Bit"]
IO_HEADER = ["ID", "Key", "Description", "Address", "Bit"]

TABLE_FILENAMES = {
    "alarm": "ErrorCode_App.csv",
    "input": "InputDefine.csv",
    "output": "OutputDefine.csv",
}


# ============================================================
# 文本读取
# ============================================================
def read_text(path):
    """读取文本，返回 (内容, 编码名称)。兼容 UTF-8 / UTF-16 / GBK。"""
    with open(path, "rb") as f:
        data = f.read()
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "UTF-8 BOM"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "UTF-16"
    if not data:
        return "", "空文件"
    try:
        return data.decode("utf-8"), "UTF-8"
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gb18030"), "GBK"
    except UnicodeDecodeError:
        return data.decode("gb18030", errors="replace"), "GBK(有非法字节)"


def logical_lines(text):
    """合并反斜杠续行，返回逻辑行列表。"""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        stripped = line.rstrip()
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        out.append(buf + line)
        buf = ""
    if buf:
        out.append(buf)
    return out


# ============================================================
# 描述文本清理
# ============================================================
def clean_alarm_desc(comment):
    """报警描述：去掉 Modbus 地址标记、二级注释、--说明、多余空白。"""
    c = (comment or "").strip()
    c = c.replace("//", " ")
    c = re.sub(r"\d{3}\s*\.\s*[0-9a-fA-F]{1,2}", "", c)   # 398.00 / 410.0a
    c = re.sub(r"\s*-{2,}\s*.*$", "", c)                  # --临时说明
    c = re.sub(r"[（(]\s*预\s*留\s*[)）]", "", c)          # (预留)
    c = re.sub(r"\s+", " ", c)
    return c.strip(" \t-—，,。.:：")


PLACEHOLDER_KEYS = ("废弃", "无用", "未用", "未使用", "不使用",
                    "预留", "保留", "备用", "可注释", "不接")


def placeholder_reason(text, section=""):
    """注释/段落里出现废弃、无用、预留等字样时返回原因。"""
    for source, value in (("注释", text), ("段落", section)):
        for key in PLACEHOLDER_KEYS:
            if key in (value or ""):
                return f"{source}含“{key}”"
    return None


def clean_io_desc(comment):
    """IO 描述：取注释首段（空格/括号/冒号之前），去掉 --/-无用 等尾注。"""
    c = (comment or "").strip()
    c = re.sub(r"\s*\d{3}\.\d{1,2}\s*$", "", c)
    c = re.sub(r"\s*-{2,}.*$", "", c)
    m = re.search(r"[\s　（(：:]", c)
    if m:
        c = c[:m.start()]
    c = c.strip(" \t-—，,。.")
    # 脉冲/方向是驱动器专用脚，不作为 HMI 点位描述
    if re.fullmatch(r"(脉冲|方向)\s*\d+", c):
        return ""
    # 注释本身就是占位标记时，不写成描述
    if re.fullmatch("|".join(PLACEHOLDER_KEYS) + r"|备用点|预留点", c):
        return ""
    return c


def clean_axis_name(comment, member_name):
    """轴名：去掉行首编号（axis1 / 轴1 / 1 / 1、等）与说明性后缀。

    常见注释格式：
        1 1号平移X轴 / 2、2号平移X轴 / axis3 切刀轴 / 轴4-后剥轴
    """
    c = (comment or "").strip()
    c = re.sub(r"^(?:AXIS|axis)\s*\d+\s*[:：.、\-—]?\s*", "", c, flags=re.I)
    c = re.sub(r"^轴\s*\d+\s*[:：.、\-—]?\s*", "", c)
    # 编号 + 分隔符（顿号/点/冒号/短横/空白）；"1号平移X轴" 这类名称不会被误删
    c = re.sub(r"^\d+\s*[、.．,，:：\-—]\s*", "", c)
    c = re.sub(r"^\d+[ \t　]+", "", c)
    m = re.search(r"[\s　（(：:]", c)
    if m:
        c = c[:m.start()]
    c = c.strip(" \t-—，,。.、")
    if not c or re.fullmatch(r"[\d\s#.\-]*", c):
        # 注释只有编号/为空：退回枚举成员名（如 Axis_FrontMove -> Front Move）
        c = re.sub(r"^axis_?", "", member_name, flags=re.I)
        c = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", c).replace("_", " ").strip()
    return c


# ============================================================
# alarm.h 解析
# ============================================================
RE_ALARM_FIXED = re.compile(
    r"^#define\s+([A-Za-z]\w*)\s+(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?://\s*(.*))?$")
RE_ALARM_PARAM = re.compile(
    r"^#define\s+([A-Za-z]\w*)\s*\(\s*(\w+)\s*\)\s+(\d+)\s*,\s*(\d+)\s*,\s*([^/]+?)\s*(?://\s*(.*))?$")


def _parse_bit_expr(expr, param):
    """解析 bit 表达式，返回相对参数开头的偏移。"""
    e = (expr or "").strip()
    if not e or e == param:
        return 0
    p = re.escape(param)
    for pat, sign in (
        (rf"^{p}\s*\+\s*(\d+)$", 1),
        (rf"^(\d+)\s*\+\s*{p}$", 1),
        (rf"^{p}\s*-\s*(\d+)$", -1),
        (rf"^(\d+)\s*-\s*{p}$", -1),
    ):
        m = re.fullmatch(pat, e)
        if m:
            return sign * int(m.group(1))
    return 0


def parse_alarm_macros(text):
    """解析报警宏。返回 {name, level, word, bit|param, offset, comment, line} 列表。"""
    macros = []
    for no, line in enumerate(logical_lines(text), 1):
        s = line.strip()
        if not s.startswith("#define"):
            continue
        m = RE_ALARM_PARAM.match(s)
        if m:
            macros.append(dict(
                name=m.group(1), level=int(m.group(3)), word=int(m.group(4)),
                bit=None, param=m.group(2), offset=_parse_bit_expr(m.group(5), m.group(2)),
                comment=(m.group(6) or "").strip(), line=no, is_param=True))
            continue
        m = RE_ALARM_FIXED.match(s)
        if m:
            macros.append(dict(
                name=m.group(1), level=int(m.group(2)), word=int(m.group(3)),
                bit=int(m.group(4)), param=None, offset=0,
                comment=(m.group(5) or "").strip(), line=no, is_param=False))
    # 只保留报警宏（ALM 前缀）；若工程没有 ALM 前缀，则全部保留
    alm = [m for m in macros if m["name"].upper().startswith("ALM")]
    return alm if alm else macros


AXIS_NAME_KEYS = ("axis", "limit", "servo", "reset")


def is_axis_alarm_macro(macro):
    """判断参数化报警宏是否按“轴”展开。

    真正的轴报警：AxisErr / Limit / NLimit / PLimit / RESET_E / Servo，
    或注释里提到“轴”。Rollouttime、Outstate、pressure、Laser 这类
    以点号为参数的模板宏不按轴展开，避免产生大量误报冲突。
    """
    base = re.sub(r"^ALM\d+_?", "", macro["name"], flags=re.I).lower()
    if any(key in base for key in AXIS_NAME_KEYS):
        return True
    comment = (macro["comment"] or "").lower()
    return "轴" in comment or "axis" in comment


def param_base_desc(macro):
    """参数化报警宏的基础描述（轴名前缀由展开时拼接）。"""
    base = re.sub(r"^ALM\d+_?", "", macro["name"], flags=re.I).lower()
    comment = clean_alarm_desc(macro["comment"])
    if "正限位" in comment:
        return "正限位报警"
    if "负限位" in comment:
        return "负限位报警"
    if "reset" in base:
        return "复位超时"
    if "neglimit" in base or "nlimit" in base:
        return "负限位报警"
    if "poslimit" in base or "plimit" in base:
        return "正限位报警"
    if any(k in base for k in ("axiserr", "axis_alarm", "axalarm", "servo", "limit")):
        return "电机报警" if macro["level"] >= 4 else "限位报警"
    if comment:
        return comment
    return re.sub(r"^ALM\d+_?", "", macro["name"], flags=re.I).replace("_", " ")


def axis_desc(axis_cn, base_desc):
    """轴名 + 基础描述。

    '前端子轴' + '限位报警' -> '前端子轴限位报警'
    '沾锡升降' + '限位报警' -> '沾锡升降轴限位报警'
    '送锡轴1'  + '限位报警' -> '送锡轴1限位报警'（名称已含“轴”，不再重复）
    """
    if not axis_cn:
        return base_desc
    if base_desc.startswith("轴") or "轴" in axis_cn:
        result = axis_cn + base_desc
    else:
        result = axis_cn + "轴" + base_desc
    while "轴轴" in result:
        result = result.replace("轴轴", "轴")
    return result


# ============================================================
# iodefine.h 解析
# ============================================================
RE_ENUM = re.compile(
    r"typedef\s+enum[^{]*\{(?P<body>.*?)\}\s*(?P<name>\w+)\s*;", re.S | re.I)


def parse_axes(text):
    """解析 AxisNum 枚举，返回 [(成员名, 中文轴名)]。只取带注释的成员。"""
    blocks = list(RE_ENUM.finditer(text))
    if not blocks:
        return []

    def _axis_score(block):
        name = block.group("name").lower()
        body = block.group("body")
        score = 100 if name == "axisnum" else (50 if "axis" in name else 0)
        score += min(len(re.findall(r"\w*axis\w*", body, re.I)), 30) * 2
        return score

    # 优先 AxisNum；其次枚举名含 axis；再按成员名中 axis 的数量
    blocks.sort(key=_axis_score, reverse=True)
    for block in blocks:
        members = []
        for raw in block.group("body").splitlines():
            s = raw.strip()
            if not s or s.startswith(("//", "/*", "*", "#", "[")):
                continue
            block_comment = ""
            bm = re.search(r"/\*\s*(.*?)\s*\*/", s)
            if bm:
                block_comment = bm.group(1).strip()
                s = re.sub(r"/\*.*?\*/", " ", s)
            code, _, comment = s.partition("//")
            code = code.strip().rstrip(",").strip()
            if not code:
                continue
            m = re.match(r"^(\w+)", code)
            if m:
                members.append((m.group(1), comment.strip() or block_comment))
        if not members:
            continue
        if any(comment for _, comment in members):
            # 只去掉尾部无注释的占位成员；中间成员必须保留，否则轴号会整体错位
            while members and not members[-1][1]:
                members.pop()
        if not members:
            continue
        return [(name, clean_axis_name(comment, name)) for name, comment in members]
    return []


RE_MAPPER_DEF = re.compile(
    r"^#\s*define\s+(E?[XY]\d*)\s*\(\s*(\w+)\s*\)\s+(.+?)\s*$")
RE_IO_DEF = re.compile(
    r"^#define\s+([A-Za-z]\w*)\s+(E?[XY]\d*)\s*\(\s*([^()]+?)\s*\)\s*(?://\s*(.*))?$")


def _safe_eval(expr, env):
    """只允许四则运算的表达式求值。"""
    for key, val in env.items():
        expr = re.sub(rf"\b{re.escape(key)}\b", str(val), expr)
    tree = ast.parse(expr, mode="eval")
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Load,
               ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
               ast.USub, ast.UAdd, ast.Pow)
    for node in ast.walk(tree):
        if not isinstance(node, allowed):
            raise ValueError(expr)
    return eval(compile(tree, "<expr>", "eval"), {"__builtins__": {}}, {})


def _collect_mappers(text, only_extension=False):
    """收集 X/Y/EXk/EYk 映射宏：{名称: (参数名, 表达式)}。"""
    mappers = {}
    for line in logical_lines(text):
        code = line.split("//", 1)[0].strip()
        m = RE_MAPPER_DEF.match(code)
        if not m:
            continue
        name, param, expr = m.group(1), m.group(2), m.group(3)
        expr = re.sub(r"/\*.*?\*/", "", expr).strip()
        if not expr or re.search(r"[;{}]", expr):
            continue
        if only_extension and name in ("X", "Y"):
            continue
        mappers[name] = (param, expr)
    return mappers


def _mapper_physical(expr, param, value):
    """求映射宏结果（zero-based 物理点号），兼容 X(24+(a)) 与 (a + 30 - 1)。"""
    code = re.sub(r"/\*.*?\*/", "", expr).strip()
    code = re.sub(rf"\b{re.escape(param)}\b", f"({value})", code)
    m = re.fullmatch(r"(X|Y)\s*\((.*)\)", code, re.S)
    if m:
        return int(_safe_eval(m.group(2), {})) - 1
    return int(_safe_eval(code, {}))


def _reserved_entry(entries, channel):
    """用户选择忽略/清空时，保留一条空描述预留行。"""
    base = entries[0] if entries else {"line": 0}
    return dict(name="", desc="", line=base.get("line", 0),
                cid=f"__reserved__:{channel}", comment="", placeholder=None,
                reserved=True)


def _iter_io_defines(text, warnings):
    """遍历 iodefine 的 IO 宏，解析通道与所在段落。"""
    lines = logical_lines(text)
    mappers = _collect_mappers(text)
    section_text = ""
    defined_since_comment = False
    for no, line in enumerate(lines, 1):
        s = line.strip()
        if not s:
            section_text = ""
            defined_since_comment = False
            continue
        if s.startswith(("//", "/*", "*")):
            # 上一组定义之后出现的新注释行，视为一个新段落
            if defined_since_comment:
                section_text = ""
                defined_since_comment = False
            section_text += " " + re.sub(r"^[/\s*]+", "", s)
            continue
        if not s.startswith("#define"):
            section_text = ""
            defined_since_comment = False
            continue
        defined_since_comment = True
        m = RE_IO_DEF.match(s)
        if not m:
            continue
        name, callee, arg, comment = (
            m.group(1), m.group(2), m.group(3).strip(), m.group(4) or "")
        if callee in ("X", "Y"):
            try:
                channel = int(arg)
            except ValueError:
                warnings.append(f"{name}: 无法解析通道号 {callee}({arg})，已跳过")
                continue
        else:
            if callee not in mappers:
                warnings.append(f"{name}: 未找到映射宏 {callee}，已跳过")
                continue
            param, expr = mappers[callee]
            try:
                channel = _mapper_physical(expr, param, int(arg)) + 1
            except (ValueError, SyntaxError):
                warnings.append(f"{name}: 无法解析通道号 {callee}({arg})，已跳过")
                continue
        if channel <= 0:
            warnings.append(f"{name}: 通道号 {channel} 无效，已跳过")
            continue
        is_input = callee.startswith("X") or callee.startswith("EX")
        yield dict(no=no, name=name, callee=callee, arg=arg, comment=comment,
                   section=section_text, channel=channel,
                   direction="in" if is_input else "out")


def infer_io_layout(text):
    """从 iodefine 的“主卡 / 拓展卡”分段注释推断主卡点数、卡容量与最大通道。

    返回 {in_main, out_main, in_caps, out_caps, in_max, out_max}；
    无法推断的项为 None / 空列表。
    """
    result = dict(in_main=None, out_main=None, in_caps=[], out_caps=[],
                  in_max=None, out_max=None)
    expansion_min = {"in": None, "out": None}
    counted_sections = set()
    for item in _iter_io_defines(text, []):
        direction, channel = item["direction"], item["channel"]
        max_key = "in_max" if direction == "in" else "out_max"
        if result[max_key] is None or channel > result[max_key]:
            result[max_key] = channel
        section = item["section"]
        if any(k in section for k in ("拓展", "扩展")):
            if expansion_min[direction] is None or channel < expansion_min[direction]:
                expansion_min[direction] = channel
            # 段落里写了 “32个” 之类的容量时一并采用
            if section not in counted_sections:
                counted_sections.add(section)
                match = re.search(r"(\d+)\s*个", section)
                if match:
                    count = int(match.group(1))
                    if 0 < count <= CARD_STRIDE * 16:
                        result["in_caps" if direction == "in" else "out_caps"].append(count)
    if expansion_min["in"] is not None and expansion_min["in"] > 1:
        result["in_main"] = expansion_min["in"] - 1
    if expansion_min["out"] is not None and expansion_min["out"] > 1:
        result["out_main"] = expansion_min["out"] - 1
    return result


def parse_io_channels(text, warnings, choices=None):
    """解析 iodefine.h 中输入/输出通道。

    返回 (inputs, outputs, conflicts, placeholders)。
    通道号为 1-based 逻辑点号：EX1(a)=X(24+a) -> 24+a；EY1(a)=(a+30-1) -> 30+a。
    choices: {("io_in"|"io_out", 通道号): 候选 id 或 None(忽略/清空)}。
    placeholders: 注释或所在段落标记了废弃/无用/预留的点，供界面确认。
    """
    groups = {"in": {}, "out": {}}
    for item in _iter_io_defines(text, warnings):
        direction = item["direction"]
        groups[direction].setdefault(item["channel"], []).append(dict(
            name=item["name"], desc=clean_io_desc(item["comment"]),
            line=item["no"], cid=f"{item['name']}:{item['no']}",
            comment=item["comment"],
            placeholder=placeholder_reason(item["comment"], item["section"])))

    inputs, outputs, conflicts, placeholders = {}, {}, [], []
    for direction, table, kind, word in (("in", inputs, "io_in", "输入"),
                                         ("out", outputs, "io_out", "输出")):
        for channel in sorted(groups[direction]):
            entries = groups[direction][channel]
            # 完全相同的重复定义（名称+描述一致）只保留一条
            unique, signatures = [], set()
            for entry in entries:
                signature = (entry["name"], entry["desc"])
                if signature in signatures:
                    continue
                signatures.add(signature)
                unique.append(entry)
            entries = unique
            key = (kind, channel)

            if len(entries) == 1:
                entry = entries[0]
                explicit = bool(choices and key in choices)
                chosen = entry
                if explicit:
                    cid = choices[key]
                    chosen = (None if cid is None
                              else next((e for e in entries if e["cid"] == cid), entry))
                elif entry.get("placeholder"):
                    # 默认把废弃/无用/预留点按预留处理（清空描述）
                    chosen = None
                if entry.get("placeholder"):
                    placeholders.append(dict(
                        kind="placeholder", key=key,
                        table=("input" if kind == "io_in" else "output"),
                        label=f"疑似占位点：{word}通道 {channel}",
                        reason=entry["placeholder"],
                        candidates=entries, default="__skip__"))
                table[channel] = (chosen if chosen is not None
                                  else _reserved_entry(entries, channel))
                continue

            explicit = bool(choices and key in choices)
            chosen = None
            if explicit:
                cid = choices[key]
                if cid is not None:
                    chosen = next((e for e in entries if e["cid"] == cid), None)
                    if chosen is None:
                        warnings.append(
                            f"{word}通道 {channel} 的选择无效（{cid}），按默认处理")
                        explicit = False
            if not explicit:
                active = [e for e in entries if not e.get("placeholder")]
                if active:
                    chosen = active[0]
                    if not chosen["desc"]:
                        for entry in active[1:]:
                            if entry["desc"]:
                                chosen = dict(chosen, desc=entry["desc"])
                                break
                else:
                    chosen = None   # 全部是占位点 → 默认按预留处理

            who = "、".join(f"{e['name']}（第 {e['line']} 行）" for e in entries)
            if explicit:
                action = (f"已按用户选择保留 {chosen['name']}（第 {chosen['line']} 行）"
                          if chosen else "已按用户选择忽略该点")
                warnings.append(f"{word}通道 {channel} 冲突：{who}，{action}")
            elif chosen is None:
                warnings.append(
                    f"{word}通道 {channel} 重复定义：{who}，"
                    f"全部为废弃/无用/预留点，默认按预留处理")
            elif chosen["cid"] != entries[0]["cid"]:
                warnings.append(
                    f"{word}通道 {channel} 重复定义：{who}，"
                    f"第一条为占位点，默认保留 {chosen['name']}（第 {chosen['line']} 行）")
            else:
                first = entries[0]
                if chosen["desc"] != first["desc"]:
                    warnings.append(
                        f"{word}通道 {channel} 重复定义：{who}，"
                        f"前者描述为空，采用「{chosen['desc']}」")
                elif any(e["desc"] and first["desc"] and e["desc"] != first["desc"]
                         for e in entries[1:]):
                    warnings.append(
                        f"{word}通道 {channel} 重复定义：{who}，描述不同，保留第一条")
                else:
                    warnings.append(f"{word}通道 {channel} 重复定义：{who}，保留第一条")

            conflicts.append(dict(kind=kind, key=key,
                                  table=("input" if kind == "io_in" else "output"),
                                  label=f"{word}通道 {channel}",
                                  candidates=entries,
                                  default=chosen["cid"] if chosen else "__skip__"))
            if chosen is not None:
                table[channel] = chosen
            elif explicit or not any(not e.get("placeholder") for e in entries):
                table[channel] = _reserved_entry(entries, channel)
    return inputs, outputs, conflicts, placeholders


# ============================================================
# 报警表生成
# ============================================================
def build_alarm_rows(macros, axes, warnings, choices=None):
    """展开报警宏，返回 (行列表, 冲突列表)。

    choices: {("alarm", 级别, 字号, 位号): 候选 id 或 None(忽略)}。
    """
    valid, invalid = [], []
    for m in macros:
        if 1 <= m["level"] <= 9 and 0 <= m["word"] <= 15:
            valid.append(m)
        else:
            invalid.append(m)
    for m in invalid:
        warnings.append(
            f"{m['name']}: 等级/字号异常 L{m['level']}.{m['word']}"
            f"（第 {m['line']} 行），已跳过")
    macros = valid

    candidates = {}       # (level, word, bit) -> [候选定义]
    fixed_bit0 = set()    # 被固定宏占用 bit0 的 (level, word)

    fixed = [m for m in macros if not m["is_param"]]
    all_params = [m for m in macros if m["is_param"]]
    params = [m for m in all_params if is_axis_alarm_macro(m)]
    skipped_params = [m for m in all_params if not is_axis_alarm_macro(m)]
    if skipped_params:
        names = "、".join(f"{m['name']}({m['param']})" for m in skipped_params)
        warnings.append(
            f"以下参数化宏不是轴报警，未按轴展开：{names}"
            f"（如需进表请改写为固定宏）")

    for m in fixed:
        if m["bit"] == 0:
            fixed_bit0.add((m["level"], m["word"]))

    for m in fixed:
        key = (m["level"], m["word"], m["bit"])
        candidates.setdefault(key, []).append(dict(
            desc=clean_alarm_desc(m["comment"]) or m["name"],
            name=m["name"], line=m["line"],
            cid=f"{m['name']}:{m['line']}"))

    if params and not axes:
        warnings.append("alarm.h 包含带参数报警宏，但 iodefine.h 未识别到轴，未展开")

    for m in params:
        lv, word = m["level"], m["word"]
        base = 1 if (lv, word) in fixed_bit0 else 0
        base_desc = param_base_desc(m)
        for index, (member, axis_cn) in enumerate(axes):
            bit = m["offset"] + base + index
            if bit < 0:
                continue
            key = (lv, word, bit)
            candidates.setdefault(key, []).append(dict(
                desc=axis_desc(axis_cn, base_desc),
                name=f"{m['name']}(轴{index + 1})", line=m["line"],
                cid=f"{m['name']}:{m['line']}#{index + 1}"))

    slots, conflicts = {}, []
    for key in sorted(candidates):
        lv, word, bit = key
        entries = candidates[key]
        if len(entries) == 1:
            slots[key] = entries[0]["desc"]
            continue

        choice_key = ("alarm", lv, word, bit)
        explicit = bool(choices and choice_key in choices)
        chosen = None
        if explicit:
            cid = choices[choice_key]
            if cid is not None:
                chosen = next((e for e in entries if e["cid"] == cid), None)
                if chosen is None:
                    warnings.append(
                        f"报警地址 L{lv}.{word}.{bit} 的选择无效（{cid}），按默认处理")
                    explicit = False
        if not explicit:
            chosen = entries[0]   # 默认：固定宏优先（固定宏先加入候选）

        who = "、".join(f"{e['name']}（第 {e['line']} 行）" for e in entries)
        if explicit:
            action = (f"已按用户选择保留 {chosen['name']}"
                      if chosen else "已按用户选择忽略该地址")
            warnings.append(f"报警地址 L{lv}.{word}.{bit} 冲突：{who}，{action}")
        else:
            warnings.append(
                f"报警地址 L{lv}.{word}.{bit} 冲突：{who}，"
                f"保留第一条「{entries[0]['desc']}」")

        conflicts.append(dict(kind="alarm", key=choice_key, table="alarm",
                              label=f"报警地址 L{lv}.{word}.{bit}",
                              candidates=entries,
                              default=entries[0]["cid"]))
        if chosen is not None:
            slots[key] = chosen["desc"]

    blocks = {}
    for (lv, word, bit) in slots:
        if bit >= 32:
            warnings.append(
                f"报警位 L{lv}.{word}.{bit} 超出 0~31（每个字号只有 32 位），已忽略")
            continue
        blocks.setdefault((lv, word), []).append(bit)

    rows, index, used_addr = [], 0, {}
    for (lv, word) in sorted(blocks):
        max_bit = max(blocks[(lv, word)])
        if lv == 1:
            max_bit = max(max_bit, 15)   # 1 级报警固定占满 16 位
        for bit in range(max_bit + 1):
            addr = ALARM_BASE + ((lv - 1) * 4 + word) * 2 + bit // 16
            low = bit % 16
            slot = (addr, low)
            if slot in used_addr:
                warnings.append(
                    f"报警地址冲突：L{lv}.{word}.{bit} 与 {used_addr[slot]} "
                    f"都映射到 {addr},{low}，已跳过后者")
                continue
            used_addr[slot] = f"L{lv}.{word}.{bit}"
            text = slots.get((lv, word, bit), "")
            label = f"L{lv}.{word}.{bit}"
            desc = label if not text else f"{label} {text}"
            rows.append(dict(id=None, key=str(index), desc=desc,
                             addr=addr, bit=low, filler=not text))
            index += 1
    return rows, conflicts


# ============================================================
# 输入 / 输出表生成
# ============================================================
def card_local(channel, main, caps):
    """返回 (卡号, 卡内点号)。卡号 0 = 主卡，1.. = 扩展卡；点号从 1 开始。

    main=None 表示没有分卡信息（全部视为主卡）；
    main=0 表示主卡没有点，全部点从第 1 张扩展卡开始。
    """
    caps = [int(c) for c in (caps or []) if int(c) > 0]
    if main is None:
        return 0, channel
    if main > 0 and channel <= main:
        return 0, channel
    over = channel - main
    for index, cap in enumerate(caps, start=1):
        if over <= cap:
            return index, over
        over -= cap
    if not caps:
        return 1, over          # 未知扩展卡容量：全部归入第 1 张扩展卡
    last = caps[-1]
    card = len(caps) + 1 + (over - 1) // last
    return card, (over - 1) % last + 1


def io_key(prefix, card, local):
    """主卡 -> X1/Y1；扩展卡 -> EX1(1)/EY1(1)。"""
    if card <= 0:
        return f"{prefix}{local}"
    return f"E{prefix}{card}({local})"


# 增量更新时，新点位的 Key 跟随已有表的写法。
# 支持：1#X1、EX1(1)、2EY0、EY1、X1 / Y1。
_KEY_PATTERNS = (
    ("hash", re.compile(r"^(\d+)#([XY])(\d+)$", re.I)),
    ("ex_paren", re.compile(r"^E([XY])(\d+)\((\d+)\)$", re.I)),
    ("ex_lead", re.compile(r"^(\d+)E([XY])(\d+)$", re.I)),
    ("ex_bare", re.compile(r"^E([XY])(\d+)$", re.I)),
    ("plain", re.compile(r"^([XY])(\d+)$", re.I)),
)


def parse_io_key(key, letter):
    """解析已有 Key，返回 (风格, 卡号, 数字后缀)；无法识别返回 None。"""
    text = (key or "").strip()
    for family, pattern in _KEY_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        if family == "hash":
            card, axis, suffix = (int(match.group(1)), match.group(2),
                                  int(match.group(3)))
        elif family == "ex_paren":
            axis, card, suffix = (match.group(1), int(match.group(2)),
                                  int(match.group(3)))
        elif family == "ex_lead":
            card, axis, suffix = (int(match.group(1)), match.group(2),
                                  int(match.group(3)))
        elif family == "ex_bare":
            axis, card, suffix = match.group(1), 1, int(match.group(2))
        else:
            axis, card, suffix = match.group(1), 0, int(match.group(2))
        return (family, card, suffix) if axis.upper() == letter else None
    return None


def io_slot_info(addr, bit, direction, project_type, key_layout):
    """由地址/位反推 (卡号, 卡内点号)；卡号 0 = 主卡。"""
    base = INPUT_BASE if direction == "in" else OUTPUT_BASE
    offset = (int(addr) - base) * 16 + int(bit)
    if offset < 0:
        return None
    if project_type == "pulse":
        return (offset // (CARD_STRIDE * 16),
                offset % (CARD_STRIDE * 16) + 1)
    main, caps = key_layout or (None, [])
    return card_local(offset + 1, main, caps)


def _plain_key_base(card, key_layout):
    """X/Y 连续编号时，该卡第一个点的全局通道号偏移。"""
    if card <= 0:
        return 0
    main, caps = key_layout or (None, [])
    if main is None:
        return 0
    return main + sum(caps[:card - 1])


def _most_common_family(families):
    return min(families, key=lambda name: (-len(families[name]), name))


def _most_common_value(values):
    counts = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return min(counts, key=lambda value: (-counts[value], value))


def detect_io_key_style(rows, direction, project_type, key_layout):
    """从已有表推断 Key 写法；没有可识别 Key 时返回 None。"""
    letter = "X" if direction == "in" else "Y"
    per_card, counts = {}, {}
    for row in rows:
        addr, bit = _to_int(row.get("addr")), _to_int(row.get("bit"))
        if addr is None or bit is None:
            continue
        slot = io_slot_info(addr, bit, direction, project_type, key_layout)
        parsed = parse_io_key(row.get("key"), letter)
        if slot is None or not parsed:
            continue
        family, _card, suffix = parsed
        card, local = slot
        per_card.setdefault(card, {}).setdefault(family, []).append(
            suffix - local)
        counts[family] = counts.get(family, 0) + 1
    if not per_card:
        return None

    main_family = (_most_common_family(per_card[0])
                   if 0 in per_card else
                   ("plain" if counts.get("plain") else "ex_paren"))
    if 0 in per_card and "hash" in per_card[0]:
        main_family = "hash"

    exp_families = {name for name in counts if name not in ("plain", "hash")}
    hash_count = counts.get("hash", 0)
    exp_count = sum(counts.get(name, 0) for name in exp_families)
    if hash_count and hash_count >= exp_count:
        fallback = "hash"
    elif exp_families:
        fallback = ("ex_paren" if "ex_paren" in exp_families else "ex_lead")
    else:
        fallback = "plain"

    cards = {}
    for card, families in per_card.items():
        # 同一张卡同时出现 1#/2# 与 EX/EY 时，优先沿用 # 写法；
        # 旧表里手工写的 # 通常比后来生成的 EX/EY 更能代表原始约定。
        if "hash" in families:
            family = "hash"
        elif card == 0:
            family = main_family
        else:
            family = _most_common_family(families)
        offsets = families.get(family) or []
        if offsets:
            offset = _most_common_value(offsets)
        elif family == "plain":
            offset = _plain_key_base(card, key_layout)
        else:
            offset = 0
        cards[card] = (family, offset)
    return dict(letter=letter, cards=cards, fallback=fallback,
                key_layout=key_layout)


def format_io_key(style, card, local):
    """按已有表风格生成新点位的 Key。"""
    if not style:
        return None
    if card in style["cards"]:
        family, offset = style["cards"][card]
    else:
        family = style["fallback"]
        offset = (_plain_key_base(card, style["key_layout"])
                  if family == "plain" else 0)
    number = local + offset
    letter = style["letter"]
    if family == "hash":
        return f"{card + 1}#{letter}{number}"
    if family == "ex_paren":
        return f"{letter}{number}" if card <= 0 else f"E{letter}{card}({number})"
    if family == "ex_lead":
        return f"{letter}{number}" if card <= 0 else f"{card}E{letter}{number}"
    if family == "ex_bare":
        if card <= 0:
            return f"{letter}{number}"
        if card == 1:
            return f"E{letter}{number}"
        return f"{card}E{letter}{number}"
    return f"{letter}{number}"


DESC_WORDING_THRESHOLD = 0.7   # 相似度达到该值视为措辞差异，不再打扰

_DESC_DROP = set(" \t\r\n　，。、；：！？（）【】《》“”‘’·-—_/\\|,.;:!?()[]{}<>\"'")
_DESC_DIGITS = str.maketrans({
    "零": "0", "一": "1", "二": "2", "两": "2", "三": "3", "四": "4",
    "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"})


def normalize_desc(text):
    """描述归一化：全半角、大小写、空白、标点、中文数字。"""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = "".join(ch for ch in text if not ch.isspace() and ch not in _DESC_DROP)
    return text.translate(_DESC_DIGITS)


def _desc_bigrams(text):
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def compare_desc(old, new):
    """比较旧表描述与工程描述，返回 (级别, 相似度)。

    级别：same（一致）/ wording（措辞差异）/ mismatch（疑似不符）。
    只有 mismatch 会进入弹窗；wording 仅计数，不打扰。
    """
    a, b = normalize_desc(old), normalize_desc(new)
    if not a or not b or a == b:
        return "same", 1.0
    if sorted(a) == sorted(b):      # 仅顺序不同
        return "wording", 1.0
    ga, gb = _desc_bigrams(a), _desc_bigrams(b)
    score = (2.0 * len(ga & gb) / (len(ga) + len(gb))) if ga and gb else 0.0
    # 仅开头工位标识不同（A端子视觉 / B端子视觉、1号轴 / 2号轴）视为不同点，
    # 这类差异相似度很高，必须在阈值判断之前单独处理。
    if (len(a) > 2 and len(b) > 2
            and a[0].isascii() and b[0].isascii()
            and a[0].isalnum() and b[0].isalnum()
            and a[0] != b[0] and a[1:] == b[1:]):
        return "mismatch", score
    if a in b or b in a:            # 一方是另一方的补充写法
        return "wording", 1.0
    return ("wording" if score >= DESC_WORDING_THRESHOLD else "mismatch"), score


def assess_merge(existing_rows, generated_rows):
    """比较已有表与新生成表的匹配度（按 Address/Bit 槽位）。"""
    old = {}
    for row in existing_rows:
        addr, bit = _to_int(row.get("addr")), _to_int(row.get("bit"))
        if addr is None or bit is None:
            continue
        old[(addr, bit)] = (row.get("desc") or "").strip()
    new = {(row["addr"], row["bit"]): (row.get("desc") or "").strip()
           for row in generated_rows}
    common = set(old) & set(new)
    compared = [slot for slot in common if old[slot] and new[slot]]
    same = sum(1 for slot in compared if old[slot] == new[slot])
    return dict(
        existing=len(old), generated=len(new), common=len(common),
        overlap=(len(common) / len(old)) if old else 0.0,
        orphan=len(old) - len(common), added=len(new) - len(common),
        desc_compared=len(compared), desc_same=same,
        desc_ratio=(same / len(compared)) if compared else None)


def merge_verdict(stats):
    """判断已有表是否可能属于其他工程。

    地址能把对上但描述几乎全部不同，也视为可疑（同一工程不同点位）。
    """
    if not stats["existing"]:
        return "none"
    if stats["common"] == 0 or stats["overlap"] < 0.15:
        return "danger"
    if stats["overlap"] < 0.4:
        return "warn"
    if (stats["desc_compared"] >= 10
            and (stats["desc_ratio"] or 0) < 0.1):
        return "warn"
    return "ok"


def build_io_rows(chmap, direction, project_type, card_cfg, key_layout,
                  capacity, warnings):
    """按地址规则生成输入/输出行。

    card_cfg   : 脉冲型分卡容量（in_main/out_main/in_caps/out_caps）
    key_layout : (主卡点数, 扩展卡容量列表)，用于 Key 命名
    capacity   : BSP 实际点数上限；None 表示不校验

    规则：
      · 未定义的点保留为空描述预留行（地址连续，不能跳号）；
      · 超出 BSP 容量的点仍生成并标 overflow，由界面标红；
      · 地址若越出本区（输入 310~389 为报警区起点 390）则跳过并报错；
      · 同一地址出现两行时保留第一行，跳过后者。
    返回 (rows, stats)。
    """
    stats = dict(overflow=0, skipped=0)
    if not chmap:
        return [], stats

    base = INPUT_BASE if direction == "in" else OUTPUT_BASE
    prefix = "X" if direction == "in" else "Y"
    max_ch = max(chmap)
    if max_ch > MAX_IO_ROWS:
        warnings.append(
            f"{prefix} 最大通道号 {max_ch} 明显异常（可能笔误），"
            f"仅生成前 {MAX_IO_ROWS} 点")
        max_ch = MAX_IO_ROWS
    addr_main = card_cfg["in_main"] if direction == "in" else card_cfg["out_main"]
    addr_caps = card_cfg["in_caps"] if direction == "in" else card_cfg["out_caps"]
    key_main, key_caps = key_layout
    address_limit = ALARM_BASE if direction == "in" else 65536
    limit_text = ("输入区上限 390（报警区起点）" if direction == "in"
                  else "Modbus 地址上限 65535")

    rows, seen_slots, overflow_names = [], {}, []
    card_limit_skips, area_skips, collision_skips = [], [], []

    for ch in range(1, max_ch + 1):
        info = chmap.get(ch)
        if project_type == "pulse":
            card, local = card_local(ch, addr_main, addr_caps)
            if local > CARD_STRIDE * 16:
                stats["skipped"] += 1
                card_limit_skips.append((ch, local, info))
                continue
            addr = base + CARD_STRIDE * card + (local - 1) // 16
            bit = (local - 1) % 16
        else:  # 总线型：地址连续
            card, local = card_local(ch, key_main, key_caps)
            addr = base + (ch - 1) // 16
            bit = (ch - 1) % 16

        overflow = capacity is not None and ch > capacity
        if overflow:
            overflow_names.append((ch, info))

        if addr >= address_limit:
            stats["skipped"] += 1
            area_skips.append((ch, addr, bit, info))
            continue

        slot = (addr, bit)
        if slot in seen_slots:
            stats["skipped"] += 1
            collision_skips.append((ch, seen_slots[slot], slot, info))
            continue
        seen_slots[slot] = ch

        row = dict(id=None, key=io_key(prefix, card, local),
                   desc=info["desc"] if info else "",
                   addr=addr, bit=bit)
        if overflow:
            row["overflow"] = True
        rows.append(row)

    stats["overflow"] = len(overflow_names)
    word = "输入" if direction == "in" else "输出"
    if card_limit_skips:
        sample = "、".join(
            f"{prefix}{ch}(卡内 {local} 点)"
            + (f"({info['name']}:{info['line']})" if info else "")
            for ch, local, info in card_limit_skips[:5])
        warnings.append(
            f"{word}有 {len(card_limit_skips)} 个点的卡内点号超过单卡上限 "
            f"{CARD_STRIDE * 16}，地址会与下一张卡重叠，已跳过：{sample}"
            f"{' 等' if len(card_limit_skips) > 5 else ''}")
    if area_skips:
        sample = "、".join(f"{prefix}{ch}→{addr},{bit}"
                           for ch, addr, bit, _info in area_skips[:5])
        warnings.append(
            f"{word}有 {len(area_skips)} 个点超出{limit_text}，已跳过：{sample}"
            f"{' 等' if len(area_skips) > 5 else ''}")
    if collision_skips:
        sample = "、".join(
            f"{prefix}{ch} 与 {prefix}{first}→{slot[0]},{slot[1]}"
            for ch, first, slot, _info in collision_skips[:5])
        warnings.append(
            f"{word}表地址冲突 {len(collision_skips)} 处，已保留第一条：{sample}"
            f"{' 等' if len(collision_skips) > 5 else ''}")
    if overflow_names:
        sample = "、".join(
            f"{prefix}{ch}" + (f"({info['name']}:{info['line']})" if info else "")
            for ch, info in overflow_names[:5])
        warnings.append(
            f"{word}有 {len(overflow_names)} 个点超出 BSP 容量（{capacity}）：{sample}"
            f"{' 等' if len(overflow_names) > 5 else ''}；已顺延生成，预览中标红")
    return rows, stats


def _dedupe_rows(rows, label, warnings):
    """保证同一张表里 (Address, Bit) 唯一，重复时保留第一行。"""
    seen, result = {}, []
    for row in rows:
        slot = (row["addr"], row["bit"])
        if slot in seen:
            warnings.append(
                f"{label}地址重复：{row.get('key', '')} 与 {seen[slot]} 都映射到 "
                f"{slot[0]},{slot[1]}，已跳过后者")
            continue
        seen[slot] = row.get("key", "")
        result.append(row)
    return result


# ============================================================
# CSV 读写与增量合并
# ============================================================
def _to_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def write_csv(path, header, rows):
    """写入 GBK + CRLF 的 CSV（先写临时文件再替换）。"""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator=EOL)
    writer.writerow(header)
    if header[0] == "Key":
        for r in rows:
            writer.writerow([r.get("key", ""), r.get("desc", ""),
                             r.get("addr", ""), r.get("bit", "")])
    else:
        for r in rows:
            writer.writerow([r.get("id", ""), r.get("key", ""), r.get("desc", ""),
                             r.get("addr", ""), r.get("bit", "")])
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(buf.getvalue().encode(CSV_ENCODING, errors="replace"))
    except OSError as exc:
        raise OSError(f"无法写入临时文件 {os.path.basename(tmp)}：{exc}") from exc
    try:
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise OSError(
            f"无法写入 {os.path.basename(path)}：该文件可能正被 Excel / WPS / "
            f"上位机占用，或没有写入权限。请关闭占用该文件的程序后重试。"
            f"（{exc}）") from exc


def read_csv_table(path):
    """读取已有表格，返回 (表头, 行字典列表)。行字典含 key/desc/addr/bit/id。"""
    text, _ = read_text(path)
    records = list(csv.reader(io.StringIO(text)))
    if not records:
        raise ValueError(f"文件为空：{os.path.basename(path)}")
    header = [h.strip() for h in records[0]]
    lower = [h.lower() for h in header]

    def find(name):
        return lower.index(name) if name in lower else None

    idx = {k: find(k) for k in ("id", "key", "description", "address", "bit")}
    if idx["address"] is None or idx["bit"] is None:
        raise ValueError(f"表头缺少 Address/Bit：{os.path.basename(path)}")

    def cell(row, name):
        i = idx[name]
        return row[i] if i is not None and i < len(row) else ""

    out = []
    for raw in records[1:]:
        if not any(c.strip() for c in raw):
            continue
        out.append(dict(id=cell(raw, "id"), key=cell(raw, "key"),
                        desc=cell(raw, "description"),
                        addr=cell(raw, "address"), bit=cell(raw, "bit")))
    return header, out


def merge_rows(existing, generated, kind, fill_empty=True, check_desc=False,
               desc_choices=None):
    """增量合并：保留已有行（含手工修改），补入新增点，返回 (行列表, 统计)。

    kind: 'alarm' 用 Key 列；'io' 用 ID 列。
    check_desc: True 时比对旧表与工程的描述，疑似不符的记入 diff_rows
                （仅在用户开启“冲突时弹窗选择”时启用）。
    desc_choices: {(Address, Bit): 'old'|'new'|'clear'}，来自弹窗选择。
    """
    stats = dict(added=0, filled=0, kept=0, orphan=0, desc_diff=0,
                 desc_wording=0, desc_updated=0, desc_cleared=0)
    diff_rows = []
    existing = [dict(r) for r in existing]
    gen_by_slot = {(g["addr"], g["bit"]): g for g in generated}

    existing_slots = set()
    for r in existing:
        a, b = _to_int(r.get("addr")), _to_int(r.get("bit"))
        r["_slot"] = (a, b) if a is not None and b is not None else None
        if r["_slot"] is not None:
            existing_slots.add(r["_slot"])

    for r in existing:
        slot = r["_slot"]
        if slot is None:
            continue
        g = gen_by_slot.get(slot)
        if g is None:
            stats["orphan"] += 1
            continue
        old = (r.get("desc") or "").strip()
        new = (g.get("desc") or "").strip()
        if check_desc and old and new and not g.get("filler"):
            level, score = compare_desc(old, new)
            if level == "mismatch":
                stats["desc_diff"] += 1
                decision = (desc_choices or {}).get(slot, "old")
                if decision == "new":
                    r["desc"] = g["desc"]
                    stats["desc_updated"] += 1
                elif decision == "clear":
                    r["desc"] = ""
                    stats["desc_cleared"] += 1
                else:
                    stats["kept"] += 1
                diff_rows.append(dict(
                    addr=slot[0], bit=slot[1],
                    key=str(r.get("key") or r.get("id") or ""),
                    old=old, new=new, score=score))
                continue
            if level == "wording":
                stats["desc_wording"] += 1
        if (fill_empty and not old and new and not g.get("filler")):
            r["desc"] = g["desc"]
            stats["filled"] += 1
        else:
            stats["kept"] += 1

    new_rows = [g for g in generated if (g["addr"], g["bit"]) not in existing_slots]

    # 新行的 ID / Key 从已有最大值往后排
    numeric_ids = [_to_int(r.get("id")) for r in existing]
    numeric_ids = [v for v in numeric_ids if v is not None]
    numeric_keys = [_to_int(r.get("key")) for r in existing]
    numeric_keys = [v for v in numeric_keys if v is not None]
    next_id = (max(numeric_ids) + 1) if numeric_ids else 0
    next_key = (max(numeric_keys) + 1) if numeric_keys else 0

    new_sorted = sorted(new_rows, key=lambda g: (g["addr"], g["bit"]))
    counter = {"alarm": [next_key], "io": [next_id]}

    def finish(g):
        row = dict(g)
        if kind == "alarm":
            row["key"] = str(counter["alarm"][0])
            counter["alarm"][0] += 1
        else:
            row["id"] = str(counter["io"][0])
            counter["io"][0] += 1
        row.pop("_slot", None)
        return row

    result = []
    slots_order = [r["_slot"] for r in existing if r["_slot"] is not None]
    monotonic = all(slots_order[i] <= slots_order[i + 1]
                    for i in range(len(slots_order) - 1))

    if monotonic and new_sorted:
        pending_index = 0
        for r in existing:
            slot = r["_slot"]
            if slot is not None:
                while (pending_index < len(new_sorted) and
                       (new_sorted[pending_index]["addr"],
                        new_sorted[pending_index]["bit"]) < slot):
                    result.append(finish(new_sorted[pending_index]))
                    pending_index += 1
            row = dict(r)
            row.pop("_slot", None)
            result.append(row)
        while pending_index < len(new_sorted):
            result.append(finish(new_sorted[pending_index]))
            pending_index += 1
    else:
        for r in existing:
            row = dict(r)
            row.pop("_slot", None)
            result.append(row)
        for g in new_sorted:
            result.append(finish(g))

    stats["added"] = len(new_rows)
    stats["diff_rows"] = diff_rows
    return result, stats


# ============================================================
# 一键生成
# ============================================================
SKIP_DIRS = {".git", ".svn", ".hg", "build", "debug", "release", "objects",
             "node_modules", ".vscode", ".claude", "__pycache__", "out", "dist",
             "doc", "docs", "document", "documentation", "hmi_mcgs", "cmake",
             "sdk", "linker", "openocd", "tool", "tools"}


def _walk(root, max_depth=8):
    """带剪枝的目录遍历。"""
    root = os.path.abspath(root)
    base_depth = root.rstrip("\\/").count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath.rstrip("\\/").count(os.sep) - base_depth
        dirnames[:] = sorted(d for d in dirnames
                             if d.lower() not in SKIP_DIRS and not d.startswith("."))
        if depth >= max_depth:
            dirnames[:] = []
        yield dirpath, filenames


def _score_header(path):
    parts = [p.lower() for p in os.path.abspath(path).split(os.sep)]
    score = 0
    if "src" in parts:
        score += 60
    if "code" in parts:
        score += 60
    if "common" in parts:
        score += 20
    if "app" in parts:
        score += 10
    if any(p in ("doc", "docs") for p in parts):
        score -= 200
    score -= len(parts)
    return score


def find_headers(folder):
    """递归查找 alarm*.h / iodefine.h，返回 (alarm, iodefine)。"""
    alarms, iodefines = [], []
    try:
        for dirpath, filenames in _walk(folder):
            for name in filenames:
                low = name.lower()
                full = os.path.join(dirpath, name)
                if low == "iodefine.h":
                    iodefines.append(full)
                elif re.fullmatch(r"alarm\w*\.h", low):
                    alarms.append(full)
    except OSError:
        return None, None
    # 同一目录成对优先（返回真实文件名，兼容任意大小写）
    dirs = {os.path.dirname(p) for p in alarms} & {os.path.dirname(p) for p in iodefines}
    if dirs:
        best = max(dirs, key=lambda d: _score_header(os.path.join(d, "x.h")))
        try:
            names = os.listdir(best)
        except OSError:
            names = []
        alarm_name = next((n for n in names
                           if re.fullmatch(r"alarm\w*\.h", n, re.I)), None)
        io_name = next((n for n in names if n.lower() == "iodefine.h"), None)
        if alarm_name and io_name:
            return os.path.join(best, alarm_name), os.path.join(best, io_name)
    alarm = max(alarms, key=_score_header) if alarms else None
    iodefine = max(iodefines, key=_score_header) if iodefines else None
    return alarm, iodefine


def is_drive_root(path):
    drive, tail = os.path.splitdrive(os.path.abspath(path))
    return tail in ("", os.sep)


def _looks_like_bus_root(path):
    src = os.path.join(path, "src")
    return (os.path.isfile(os.path.join(path, "CMakeLists.txt"))
            and os.path.isdir(src))


def _looks_like_pulse_root(path):
    code = os.path.join(path, "Code")
    if not os.path.isdir(code):
        return False
    if os.path.basename(os.path.abspath(path)).lower() == "code":
        return False
    names = {n.lower() for n in os.listdir(code)}
    return bool(names & {"app", "lib", "user", "src", "common", "bsp"})


def find_file_ci(folder, name):
    """按不区分大小写查找文件；找不到时返回标准路径。"""
    try:
        for entry in os.listdir(folder):
            if entry.lower() == name.lower():
                return os.path.join(folder, entry)
    except OSError:
        pass
    return os.path.join(folder, name)


def locate_project_root(path):
    """从给定目录向上寻找工程根，返回 (根目录, 'bus'|'pulse'|None)。"""
    path = os.path.abspath(path)
    if os.path.isfile(path):
        path = os.path.dirname(path)
    cur = path
    for _ in range(4):
        if is_drive_root(cur):
            break
        if _looks_like_bus_root(cur):
            return cur, "bus"
        if _looks_like_pulse_root(cur):
            return cur, "pulse"
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return path, None


# ============================================================
# BSP 配置识别
# ============================================================
BSP_FILENAMES = {"bsp_config.h", "bsp_config.c", "bspconfig.h", "bspconfig.c",
                 "bsp_user_config.c"}

RE_BSP_DEFINE = re.compile(
    r"#\s*define\s+(CFG_\w+|CARD\d+_\w+|USE_CAN_EXBOARD|EX_AXIS_NUM)"
    r"\s+(\{[^}]*\}|[0-9]+[uUlL]*)")

# 老版本 bsp_user_config.c 用结构体初始化代替 CFG_* 宏，例如：
#   static bsp_user_config_t bsp_user_config = {
#       .ethercat_io_num = 2,
#       .ethercat_input_num = {32,32},
#   };
RE_BSP_INITIALIZER = re.compile(
    r"bsp_user_config_t\s+\w+\s*=\s*\{(.*?)\};", re.S)
RE_BSP_FIELD = re.compile(r"\.\s*(\w+)\s*=\s*(\{[^}]*\}|[^,\n}]+)")

# 老版本结构体里与总线型 IO 相关的字段（main_input_num 等新版本可能同时存在）
BUS_INIT_FIELDS = ("main_input_num", "main_output_num", "ethercat_io_num",
                   "ethercat_input_num", "ethercat_output_num")

PULSE_KEYS = ("USE_CAN_EXBOARD", "CARD", "EX_AXIS_NUM")
BUS_KEYS = ("CFG_MAIN_INPUT_NUM", "CFG_MAIN_OUTPUT_NUM", "CFG_ETHERCAT_INPUT_NUM",
            "CFG_ETHERCAT_OUTPUT_NUM", "CFG_ETHERCAT_IO_NUM", "CFG_AXIS_NUM_PLUSE",
            "CFG_AXIS_NUM_ETHERCAT")


def _int_value(text):
    m = re.match(r"\s*(\d+)", text)
    return int(m.group(1)) if m else 0


def _int_array(text):
    return [int(x) for x in re.findall(r"\d+", text)]


def parse_bsp_initializer(text):
    """解析老版本结构体初始化，返回 {字段名: 原始值}。"""
    match = RE_BSP_INITIALIZER.search(text)
    if not match:
        return {}
    return {name: value.strip()
            for name, value in RE_BSP_FIELD.findall(match.group(1))}


def _resolve_bsp_value(raw, macros):
    """结构体字段引用 CFG_* 宏时，用宏表里展开后的值替换。"""
    raw = (raw or "").strip()
    ref = re.fullmatch(r"[A-Za-z_]\w*", raw)
    if ref and ref.group(0) in macros:
        return macros[ref.group(0)]
    return raw


def _strip_c_comments(text):
    """逐字符剥离 C 注释，保留换行；避免把 // 注释里的 /* 误判为块注释。"""
    out = []
    index, length = 0, len(text)
    in_line = in_block = False
    while index < length:
        char = text[index]
        if in_line:
            if char == "\n":
                in_line = False
                out.append(char)
            index += 1
            continue
        if in_block:
            if text.startswith("*/", index):
                in_block = False
                index += 2
            else:
                if char == "\n":
                    out.append(char)
                index += 1
            continue
        if text.startswith("//", index):
            in_line = True
            index += 2
            continue
        if text.startswith("/*", index):
            in_block = True
            index += 2
            continue
        if char in "\"'":
            quote = char
            out.append(char)
            index += 1
            while index < length:
                out.append(text[index])
                if text[index] == "\\" and index + 1 < length:
                    index += 1
                    out.append(text[index])
                elif text[index] == quote:
                    index += 1
                    break
                index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def parse_bsp_file(path, extra_macros=None):
    """解析单个 BSP 配置文件，返回识别结果（无法识别时 type=None）。

    extra_macros: 其他 BSP 文件里的 CFG_* 宏，用于展开老版本结构体字段的引用
                  （如 .ethercat_input_num = CFG_ETHERCAT_INPUT_NUM）。
    """
    try:
        text, _ = read_text(path)
    except OSError:
        return None
    clean = _strip_c_comments(text)
    macros = dict(extra_macros or {})
    for m in RE_BSP_DEFINE.finditer(clean):
        macros[m.group(1)] = m.group(2).strip()
    values = {m.group(1): m.group(2).strip()
              for m in RE_BSP_DEFINE.finditer(clean)}
    initializer = parse_bsp_initializer(clean)
    if not values and not initializer:
        return None

    pulse_hits = sum(1 for k in values
                     if re.fullmatch(r"CARD\d+_(ENABLE|GPI_NUM|GPO_NUM)", k)
                     or k in ("USE_CAN_EXBOARD", "EX_AXIS_NUM"))
    bus_io_keys = ("CFG_MAIN_INPUT_NUM", "CFG_MAIN_OUTPUT_NUM",
                   "CFG_ETHERCAT_INPUT_NUM", "CFG_ETHERCAT_OUTPUT_NUM")
    bus_hits = (sum(1 for k in bus_io_keys if k in values)
                + sum(1 for k in BUS_INIT_FIELDS if k in initializer))
    result = dict(type=None, source=path, in_main=None, out_main=None,
                  in_caps=[], out_caps=[], caps_known=False, notes=[],
                  pulse_hits=pulse_hits, bus_hits=bus_hits)

    def init_value(field):
        """取结构体字段；引用 CFG_* 宏时展开。"""
        if field not in initializer:
            return None
        return _resolve_bsp_value(initializer[field], macros)

    if pulse_hits and not bus_hits:
        result["type"] = "pulse"
        use_can = _int_value(values.get("USE_CAN_EXBOARD", "1")) if "USE_CAN_EXBOARD" in values else 1
        enables, gpis, gpos = {}, {}, {}
        for key, val in values.items():
            m = re.fullmatch(r"CARD(\d+)_(ENABLE|GPI_NUM|GPO_NUM)", key)
            if not m:
                continue
            card, kind, num = int(m.group(1)), m.group(2), _int_value(val)
            if kind == "ENABLE":
                enables[card] = num
            elif kind == "GPI_NUM":
                gpis[card] = num
            else:
                gpos[card] = num
        if 0 in enables or 0 in gpis or 0 in gpos:
            result["in_main"] = gpis.get(0)
            result["out_main"] = gpos.get(0)
        cards = sorted(n for n in set(enables) | set(gpis) | set(gpos) if n > 0)
        in_caps, out_caps = [], []
        for card in cards:
            if use_can and enables.get(card, 0):
                if gpis.get(card, 0) > 0:
                    in_caps.append(gpis[card])
                if gpos.get(card, 0) > 0:
                    out_caps.append(gpos[card])
        result["in_caps"] = in_caps
        result["out_caps"] = out_caps
        if not cards:
            result["notes"].append("BSP 未找到 CARDn_ENABLE，扩展卡数量无法确定")
        return result

    if bus_hits:
        result["type"] = "bus"
        in_main = values.get("CFG_MAIN_INPUT_NUM")
        if in_main is None:
            in_main = init_value("main_input_num")
        out_main = values.get("CFG_MAIN_OUTPUT_NUM")
        if out_main is None:
            out_main = init_value("main_output_num")
        result["in_main"] = _int_value(in_main) if in_main is not None else None
        result["out_main"] = _int_value(out_main) if out_main is not None else None

        io_num_text = values.get("CFG_ETHERCAT_IO_NUM")
        if io_num_text is None:
            io_num_text = init_value("ethercat_io_num")
        in_text = values.get("CFG_ETHERCAT_INPUT_NUM")
        if in_text is None:
            in_text = init_value("ethercat_input_num")
        out_text = values.get("CFG_ETHERCAT_OUTPUT_NUM")
        if out_text is None:
            out_text = init_value("ethercat_output_num")
        io_num = _int_value(io_num_text) if io_num_text is not None else 0
        in_arr = _int_array(in_text) if in_text is not None else []
        out_arr = _int_array(out_text) if out_text is not None else []
        if io_num:
            in_arr, out_arr = in_arr[:io_num], out_arr[:io_num]
        result["in_caps"] = [v for v in in_arr if v > 0]
        result["out_caps"] = [v for v in out_arr if v > 0]
        result["caps_known"] = in_text is not None or out_text is not None
        return result
    return None


def find_bsp_files(root):
    found = []
    try:
        for dirpath, filenames in _walk(root):
            for name in filenames:
                if name.lower() in BSP_FILENAMES:
                    found.append(os.path.join(dirpath, name))
    except OSError:
        pass
    return found


def infer_mapper_layout(text):
    """从 iodefine.h 的 EX/EY 映射宏反推主卡点数与扩展卡容量。"""
    mappers = _collect_mappers(text, only_extension=True)
    result = dict(in_main=None, out_main=None, in_caps=[], out_caps=[])
    for prefix, main_key, caps_key in (("EX", "in_main", "in_caps"),
                                       ("EY", "out_main", "out_caps")):
        names = sorted([n for n in mappers if n.startswith(prefix)],
                       key=lambda n: int(re.sub(r"\D", "", n) or 0))
        offsets = []
        for name in names:
            param, expr = mappers[name]
            try:
                offsets.append(_mapper_physical(expr, param, 1))
            except (ValueError, SyntaxError):
                continue
        if not offsets:
            continue
        result[main_key] = offsets[0]
        for prev, cur in zip(offsets, offsets[1:]):
            if cur > prev:
                result[caps_key].append(cur - prev)
    return result


def detect_project(path):
    """识别工程类型与 IO 容量。

    返回 dict:
        root, structure('bus'|'pulse'|None), type('bus'|'pulse'|None),
        source, in_main, out_main, in_caps, out_caps, notes
    """
    root, structure = locate_project_root(path)
    notes = []
    bsp_files = find_bsp_files(root)
    # 先收集所有 BSP 文件里的 CFG_* 宏，供老版本结构体字段引用时展开
    extra_macros = {}
    for file in bsp_files:
        try:
            text, _ = read_text(file)
        except OSError:
            continue
        for m in RE_BSP_DEFINE.finditer(_strip_c_comments(text)):
            extra_macros.setdefault(m.group(1), m.group(2).strip())
    bsp_results = []
    for file in bsp_files:
        parsed = parse_bsp_file(file, extra_macros)
        if parsed:
            bsp_results.append(parsed)
    bsp = None
    if bsp_results:
        # 命中数相同时优先取 bsp_config.*（宏定义通常在配置文件里）
        bsp_results.sort(
            key=lambda r: (r["pulse_hits"] + r["bus_hits"],
                           os.path.basename(r["source"]).lower().startswith("bsp_config")
                           or os.path.basename(r["source"]).lower().startswith("bspconfig")),
            reverse=True)
        bsp = bsp_results[0]
        if len(bsp_results) > 1:
            keys = ("type", "in_main", "out_main", "in_caps", "out_caps")
            if any(bsp.get(k) != bsp_results[1].get(k) for k in keys):
                notes.append("找到多个 BSP 配置文件且结果不一致，使用 "
                             + os.path.basename(bsp["source"]))

    alarm_h, iodefine_h = find_headers(root)
    mapper = {}
    iodefine_text = ""
    if iodefine_h:
        try:
            iodefine_text, _ = read_text(iodefine_h)
            mapper = infer_mapper_layout(iodefine_text)
        except OSError:
            pass

    model_texts = [root, iodefine_text]
    if bsp and bsp.get("source"):
        try:
            model_texts.append(read_text(bsp["source"])[0])
        except OSError:
            pass
    card_model = detect_card_model(*model_texts)

    project_type = (bsp or {}).get("type") or structure
    if bsp and structure and bsp["type"] and bsp["type"] != structure:
        notes.append(f"BSP 识别为 {bsp['type']}，工程结构显示为 {structure}，以 BSP 为准")

    result = dict(root=root, structure=structure, type=project_type,
                  source=(bsp or {}).get("source"), alarm_path=alarm_h,
                  iodefine_path=iodefine_h, card_model=card_model,
                  in_main=None, out_main=None, in_caps=[], out_caps=[], notes=notes)

    if project_type == "pulse":
        result["in_main"] = mapper.get("in_main") or (bsp or {}).get("in_main")
        result["out_main"] = mapper.get("out_main") or (bsp or {}).get("out_main")
        # 卡型号硬编码规格（识别不到主卡点数时使用）
        model_spec = PULSE_CARD_SPECS.get(card_model) if card_model else None
        if model_spec:
            if result["in_main"] is None:
                result["in_main"] = model_spec["in_main"]
                notes.append(f"按卡型号 {card_model} 采用主卡输入 {model_spec['in_main']}")
            elif result["in_main"] != model_spec["in_main"]:
                notes.append(f"主卡输入推断为 {result['in_main']}，与 {card_model} 规格 "
                             f"{model_spec['in_main']} 不同，请确认")
            if result["out_main"] is None:
                result["out_main"] = model_spec["out_main"]
                notes.append(f"按卡型号 {card_model} 采用主卡输出 {model_spec['out_main']}")
            elif result["out_main"] != model_spec["out_main"]:
                notes.append(f"主卡输出推断为 {result['out_main']}，与 {card_model} 规格 "
                             f"{model_spec['out_main']} 不同，请确认")

        # 补充途径：iodefine 的“主卡/拓展卡”分段注释、以及无扩展卡方向的最大通道
        layout = infer_io_layout(iodefine_text) if iodefine_text else {}

        result["in_caps"] = ((bsp or {}).get("in_caps") or mapper.get("in_caps")
                             or layout.get("in_caps") or [])
        result["out_caps"] = ((bsp or {}).get("out_caps") or mapper.get("out_caps")
                              or layout.get("out_caps") or [])
        if bsp and mapper.get("in_caps") and bsp.get("in_caps") and \
                mapper["in_caps"] != bsp["in_caps"]:
            notes.append(f"输入扩展卡容量：BSP {bsp['in_caps']}，映射宏 {mapper['in_caps']}，以 BSP 为准")
        if bsp and mapper.get("out_caps") and bsp.get("out_caps") and \
                mapper["out_caps"] != bsp["out_caps"]:
            notes.append(f"输出扩展卡容量：BSP {bsp['out_caps']}，映射宏 {mapper['out_caps']}，以 BSP 为准")

        if result["in_main"] is None:
            if layout.get("in_main") is not None:
                result["in_main"] = layout["in_main"]
                notes.append(f"主卡输入点数按 iodefine“主卡/拓展卡”分段推断为 {result['in_main']}")
            elif not result["in_caps"] and layout.get("in_max"):
                result["in_main"] = layout["in_max"]
                notes.append(f"无输入扩展卡，主卡输入点数按已定义最大通道推断为 {result['in_main']}")
        if result["out_main"] is None:
            if layout.get("out_main") is not None:
                result["out_main"] = layout["out_main"]
                notes.append(f"主卡输出点数按 iodefine“主卡/拓展卡”分段推断为 {result['out_main']}")
            elif not result["out_caps"] and layout.get("out_max"):
                result["out_main"] = layout["out_max"]
                notes.append(f"无输出扩展卡，主卡输出点数按已定义最大通道推断为 {result['out_main']}")
        if result["in_main"] is None or result["out_main"] is None:
            notes.append("BSP 未提供主卡点数，且无法从映射宏/分段注释推断，请手动填写")
    elif project_type == "bus":
        # 老版本 BSP 常省略主卡点数，按映射宏 -> iodefine 分段注释逐级兜底
        layout = infer_io_layout(iodefine_text) if iodefine_text else {}
        bsp = bsp or {}
        result["in_main"] = bsp.get("in_main")
        if result["in_main"] is None:
            if mapper.get("in_main") is not None:
                result["in_main"] = mapper["in_main"]
                notes.append(f"BSP 未提供主卡输入点数，按映射宏推断为 {result['in_main']}")
            elif layout.get("in_main") is not None:
                result["in_main"] = layout["in_main"]
                notes.append(f"BSP 未提供主卡输入点数，按 iodefine 分段注释推断为 "
                             f"{result['in_main']}")
        result["out_main"] = bsp.get("out_main")
        if result["out_main"] is None:
            if mapper.get("out_main") is not None:
                result["out_main"] = mapper["out_main"]
                notes.append(f"BSP 未提供主卡输出点数，按映射宏推断为 {result['out_main']}")
            elif layout.get("out_main") is not None:
                result["out_main"] = layout["out_main"]
                notes.append(f"BSP 未提供主卡输出点数，按 iodefine 分段注释推断为 "
                             f"{result['out_main']}")
        if bsp.get("caps_known"):
            result["in_caps"] = bsp.get("in_caps") or []
            result["out_caps"] = bsp.get("out_caps") or []
        else:
            result["in_caps"] = (mapper.get("in_caps") or layout.get("in_caps") or [])
            result["out_caps"] = (mapper.get("out_caps") or layout.get("out_caps") or [])
    else:
        notes.append("未找到 BSP 配置或工程结构标识，请手动选择采集类型")

    if bsp:
        for note in bsp.get("notes", []):
            notes.append(note)
    return result


def default_card_config():
    return dict(in_main=32, out_main=32, card_size=32, in_cards=1, out_cards=2)


def normalize_card_config(card_cfg):
    """把统一卡容量配置展开成逐卡容量列表。"""
    cfg = dict(card_cfg or {})
    cfg.setdefault("in_main", 32)
    cfg.setdefault("out_main", 32)
    size = max(1, int(cfg.get("card_size", 32) or 32))
    if not isinstance(cfg.get("in_caps"), (list, tuple)):
        cfg["in_caps"] = [size] * max(0, int(cfg.get("in_cards", 0) or 0))
    if not isinstance(cfg.get("out_caps"), (list, tuple)):
        cfg["out_caps"] = [size] * max(0, int(cfg.get("out_cards", 0) or 0))
    cfg["in_caps"] = [int(v) for v in cfg["in_caps"] if int(v) > 0]
    cfg["out_caps"] = [int(v) for v in cfg["out_caps"] if int(v) > 0]
    return cfg


ALL_TABLES = ("alarm", "input", "output")
TABLE_LABELS = {"alarm": "报警表", "input": "输入表", "output": "输出表"}


def generate(folder, project_type="bus", card_cfg=None, mode="fresh",
             existing_dir=None, fill_empty=True, progress=None, choices=None,
             tables=None, check_desc=False):
    """生成所选表格（按需生成，三张表相互独立）。

    tables : ("alarm","input","output") 的子集；None = 全部。
             某张表失败不会影响其他表，结果见 status/errors。

    choices: 冲突选择 {("io_in"|"io_out", 通道) / ("alarm", 级, 字, 位): 候选 id 或 None}；
             以及描述差异选择 {("desc", 表, Address, Bit): "old"|"new"|"clear"}；
             None 时按默认规则处理（占位点清空描述，冲突优先保留非占位定义，
             描述差异保留原表）。
    check_desc: True 时比对旧表与工程的描述，疑似不符的随结果返回供弹窗确认。
    """
    selected_set = set(ALL_TABLES if tables is None else tables) & set(ALL_TABLES)
    if not selected_set:
        raise ValueError("请至少选择一张表（报警表 / 输入表 / 输出表）")
    selected = [key for key in ALL_TABLES if key in selected_set]
    parse_choices = choices
    desc_choices = {}
    if choices:
        parse_choices = {}
        for choice_key, value in choices.items():
            if (isinstance(choice_key, tuple) and len(choice_key) == 4
                    and choice_key[0] == "desc"):
                desc_choices[(choice_key[1], choice_key[2], choice_key[3])] = value
            else:
                parse_choices[choice_key] = value
    status = {key: ("pending" if key in selected_set else "skipped")
              for key in ALL_TABLES}
    errors = {}

    card_cfg = normalize_card_config(card_cfg)
    warnings = []
    log = progress or (lambda msg: None)

    alarm_h, iodefine_h = find_headers(folder)

    alarm_text, alarm_enc = "", ""
    io_text, io_enc = "", ""
    io_error = None
    if iodefine_h:
        try:
            io_text, io_enc = read_text(iodefine_h)
            log(f"IO 头文件: {iodefine_h} [{io_enc}]")
        except Exception as exc:  # noqa: BLE001
            io_error = f"读取失败：{exc}"
    else:
        io_error = "未找到 iodefine.h"

    axes = parse_axes(io_text) if io_text else []
    if io_text:
        log(f"识别到 {len(axes)} 个轴")
    elif "alarm" in selected_set:
        warnings.append("未能读取 iodefine.h，参数化轴报警无法展开")

    # ---------------- 报警表 ----------------
    alarm_rows, alarm_conflicts, macros = [], [], []
    if "alarm" in selected_set:
        if not alarm_h:
            status["alarm"] = "error"
            errors["alarm"] = "未找到 alarm.h"
        else:
            try:
                alarm_text, alarm_enc = read_text(alarm_h)
                log(f"报警头文件: {alarm_h} [{alarm_enc}]")
                macros = parse_alarm_macros(alarm_text)
                if not macros:
                    warnings.append("alarm.h 中未解析到报警宏，报警表为空")
                alarm_rows, alarm_conflicts = build_alarm_rows(
                    macros, axes, warnings, parse_choices)
                status["alarm"] = "ok"
            except Exception as exc:  # noqa: BLE001
                status["alarm"] = "error"
                errors["alarm"] = f"解析失败：{exc}"
        if status["alarm"] == "error":
            warnings.append(f"报警表未生成：{errors['alarm']}")

    # ---------------- 输入 / 输出表 ----------------
    io_selected = [key for key in ("input", "output") if key in selected_set]
    inputs, outputs, io_conflicts, io_placeholders = {}, {}, [], []
    if io_selected:
        if not io_text:
            for key in io_selected:
                status[key] = "error"
                errors[key] = io_error or "无法读取 iodefine.h"
        else:
            try:
                inputs, outputs, io_conflicts, io_placeholders = parse_io_channels(
                    io_text, warnings, parse_choices)
            except Exception as exc:  # noqa: BLE001
                io_error = f"解析失败：{exc}"
                for key in io_selected:
                    status[key] = "error"
                    errors[key] = io_error
        if io_error:
            label = "输入表" if "input" in io_selected else "输出表"
            if "input" in io_selected and "output" in io_selected:
                label = "输入/输出表"
            warnings.append(f"{label}未生成：{io_error}")

    input_rows, output_rows = [], []
    in_stats = dict(overflow=0, skipped=0)
    out_stats = dict(overflow=0, skipped=0)
    if io_text and not io_error and io_selected:
        try:
            mapper = infer_mapper_layout(io_text)
            if project_type == "pulse":
                key_in = (card_cfg["in_main"], card_cfg["in_caps"])
                key_out = (card_cfg["out_main"], card_cfg["out_caps"])
            else:
                # 总线型：地址连续，Key 的卡片归属优先按 iodefine 映射宏，其次按 BSP
                if mapper.get("in_main") is not None:
                    key_in = (mapper["in_main"], mapper.get("in_caps") or [])
                elif card_cfg.get("from_bsp") and card_cfg.get("in_main") is not None:
                    key_in = (card_cfg["in_main"], card_cfg.get("in_caps") or [])
                else:
                    key_in = (None, [])
                if mapper.get("out_main") is not None:
                    key_out = (mapper["out_main"], mapper.get("out_caps") or [])
                elif card_cfg.get("from_bsp") and card_cfg.get("out_main") is not None:
                    key_out = (card_cfg["out_main"], card_cfg.get("out_caps") or [])
                else:
                    key_out = (None, [])

            # 超限校验只针对真实容量：脉冲型按分卡配置；总线型仅在拿到 BSP 容量时校验
            if project_type == "pulse":
                cap_in = (card_cfg["in_main"] or 0) + sum(card_cfg["in_caps"])
                cap_out = (card_cfg["out_main"] or 0) + sum(card_cfg["out_caps"])
            elif card_cfg.get("from_bsp"):
                main_in = card_cfg.get("in_main")
                main_out = card_cfg.get("out_main")
                cap_in = (main_in + sum(card_cfg.get("in_caps") or [])
                          if main_in is not None else None)
                cap_out = (main_out + sum(card_cfg.get("out_caps") or [])
                           if main_out is not None else None)
            else:
                cap_in = cap_out = None

            if card_cfg.get("capacity_unknown"):
                cap_in = cap_out = None
                warnings.append("主卡点数未知，本次跳过超限校验；请手动填写主卡输入/输出点数后重新生成")

            if "input" in selected_set:
                input_rows, in_stats = build_io_rows(
                    inputs, "in", project_type, card_cfg, key_in, cap_in, warnings)
            if "output" in selected_set:
                output_rows, out_stats = build_io_rows(
                    outputs, "out", project_type, card_cfg, key_out, cap_out, warnings)
            for key in io_selected:
                if status[key] == "pending":
                    status[key] = "ok"
        except Exception as exc:  # noqa: BLE001
            for key in io_selected:
                status[key] = "error"
                errors[key] = f"生成失败：{exc}"
            warnings.append(f"输入/输出表生成失败：{exc}")

    # 最后一道保险：任何表都不允许出现重复的 (Address, Bit)
    alarm_rows = _dedupe_rows(alarm_rows, "报警表", warnings)
    input_rows = _dedupe_rows(input_rows, "输入表", warnings)
    output_rows = _dedupe_rows(output_rows, "输出表", warnings)

    tables = {"alarm": alarm_rows, "input": input_rows, "output": output_rows}
    headers = {"alarm": ALARM_HEADER, "input": IO_HEADER, "output": IO_HEADER}
    kind = {"alarm": "alarm", "input": "io", "output": "io"}
    filenames = TABLE_FILENAMES

    # ---------------- 增量合并 / 统计 ----------------
    stats = {}
    desc_diffs = []
    desc_wording = 0
    for key in ALL_TABLES:
        if status[key] != "ok":
            stats[key] = dict(added=0, filled=0, kept=0, orphan=0,
                              desc_diff=0, desc_wording=0, desc_updated=0,
                              desc_cleared=0, existing=False,
                              skipped=(status[key] == "skipped"))
            continue
        if mode == "merge":
            path = find_file_ci(existing_dir or folder, filenames[key])
            if os.path.isfile(path):
                try:
                    _, old_rows = read_csv_table(path)
                    style = None
                    if key in ("input", "output"):
                        direction = "in" if key == "input" else "out"
                        layout = key_in if key == "input" else key_out
                        style = detect_io_key_style(
                            old_rows, direction, project_type, layout)
                        if style:
                            for row in tables[key]:
                                slot = io_slot_info(
                                    row["addr"], row["bit"], direction,
                                    project_type, layout)
                                if slot is not None:
                                    row["key"] = format_io_key(
                                        style, slot[0], slot[1])
                    key_choices = {(addr, bit): value
                                   for (table, addr, bit), value
                                   in desc_choices.items()
                                   if table == key}
                    tables[key], st = merge_rows(
                        old_rows, tables[key], kind[key], fill_empty,
                        check_desc=check_desc, desc_choices=key_choices)
                    st["existing"] = True
                    stats[key] = st
                    desc_wording += st.get("desc_wording", 0)
                    for d in st.get("diff_rows", []):
                        desc_diffs.append(dict(
                            kind="desc", table=key,
                            key=("desc", key, d["addr"], d["bit"]),
                            label=(f"{TABLE_LABELS[key]} {d['key']}"
                                   f"（{d['addr']}, {d['bit']}）"),
                            default="__old__", old=d["old"], new=d["new"],
                            score=d["score"]))
                    log(f"{filenames[key]}: 已有 {len(old_rows)} 行，新增 {st['added']} 行，"
                        f"补全描述 {st['filled']} 行"
                        + ("，Key 沿用旧表写法" if style else ""))
                except Exception as exc:  # noqa: BLE001
                    warnings.append(
                        f"增量更新：{filenames[key]} 读取失败（{exc}），该表按全新方式生成")
                    stats[key] = dict(added=len(tables[key]), filled=0, kept=0,
                                      orphan=0, desc_diff=0, desc_wording=0,
                                      desc_updated=0, desc_cleared=0,
                                      existing=False)
            else:
                warnings.append(f"增量更新：未找到 {filenames[key]}，该表按全新方式生成")
                stats[key] = dict(added=len(tables[key]), filled=0, kept=0,
                                  orphan=0, desc_diff=0, desc_wording=0,
                                  desc_updated=0, desc_cleared=0,
                                  existing=False)
        else:
            stats[key] = dict(added=len(tables[key]), filled=0, kept=0,
                              orphan=0, desc_diff=0, desc_wording=0,
                              desc_updated=0, desc_cleared=0,
                              existing=False)

    # 新生成（非合并保留）的表补编号
    for key in ("input", "output"):
        if status[key] == "ok" and not stats[key].get("existing"):
            for i, row in enumerate(tables[key]):
                row["id"] = str(i)
    if status["alarm"] == "ok" and not stats["alarm"].get("existing"):
        for i, row in enumerate(tables["alarm"]):
            row["key"] = str(i)

    info = dict(alarm_path=alarm_h, iodefine_path=iodefine_h,
                alarm_encoding=alarm_enc, iodefine_encoding=io_enc,
                axes=len(axes), macro_count=len(macros),
                alarm_rows=len(tables["alarm"]),
                input_rows=len(tables["input"]),
                output_rows=len(tables["output"]),
                input_defined=sum(1 for e in inputs.values() if e.get("name")),
                output_defined=sum(1 for e in outputs.values() if e.get("name")),
                overflow_input=in_stats["overflow"],
                overflow_output=out_stats["overflow"],
                skipped_input=in_stats["skipped"],
                skipped_output=out_stats["skipped"],
                status=status, errors=errors, selected=selected)
    return dict(tables=tables, headers=headers, stats=stats,
                info=info, warnings=warnings, filenames=filenames,
                conflicts=alarm_conflicts + io_conflicts,
                placeholders=io_placeholders,
                desc_diffs=desc_diffs, desc_wording=desc_wording,
                status=status, errors=errors, selected=selected)


def export_tables(result, out_dir, backup=True, keys=None, errors=None):
    """写出所选表格，返回写出的文件列表（失败/未选择的表不写）。

    errors: 传入列表时，单张表写入失败会追加 (表名, 错误信息) 并继续写其他表；
            不传则遇到失败直接抛出异常（保持旧行为）。
    """
    if keys is None:
        keys = result.get("selected") or list(ALL_TABLES)
    keys = [key for key in ALL_TABLES if key in set(keys)]
    status = result.get("status", {})
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for key in keys:
        if status.get(key) == "error":
            continue
        path = os.path.join(out_dir, result["filenames"][key])
        if backup and os.path.isfile(path):
            bak = path + ".bak"
            try:
                with open(path, "rb") as src, open(bak, "wb") as dst:
                    dst.write(src.read())
            except OSError:
                pass
        try:
            write_csv(path, result["headers"][key], result["tables"][key])
        except OSError as exc:
            if errors is None:
                raise
            errors.append((key, str(exc)))
            continue
        written.append(path)
    return written
