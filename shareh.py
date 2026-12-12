#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
شارح — بيقرا مشروعك، ويشرحه لك بالمصري، ويقولك الغلط قبل ما تشغّل.

بيشتغل بمكتبات بايثون بس (مفيش أي تنزيل)، على ويندوز وماك ولينكس.

    python shareh.py C:\\Users\\you\\Desktop\\my-project
    python shareh.py .                      # المشروع اللي انت واقف جواه
    python shareh.py https://github.com/user/repo

بيطلّع تقرير HTML بالعربي (من اليمين للشمال) وبيفتحه، وكمان ملخص في الترمنال.
"""

import argparse
import ast
import builtins
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections import Counter, defaultdict, OrderedDict
from html import escape as hesc

VERSION = "1.0"

# ----------------------------------------------------------------------------
# إعدادات
# ----------------------------------------------------------------------------

SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", "vendor", "vendors", "third_party",
    "third-party", "dist", "build", "out", ".venv", "venv", "env", ".env",
    "site-packages", ".next", ".nuxt", ".svelte-kit", ".cache", "coverage",
    ".idea", ".vscode", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "bower_components", ".parcel-cache", "target", "bin", "obj",
}

SKIP_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "poetry.lock", "Pipfile.lock", "composer.lock", "Gemfile.lock", "Cargo.lock",
    "shareh-report.html",
}

LANG_BY_EXT = {
    ".py": "py", ".pyw": "py",
    ".js": "js", ".mjs": "js", ".cjs": "js", ".jsx": "js",
    ".ts": "js", ".tsx": "js", ".mts": "js", ".cts": "js",
    ".html": "html", ".htm": "html",
    ".css": "css", ".scss": "css",
    ".json": "json",
    ".bat": "bat", ".cmd": "bat", ".sh": "bat", ".ps1": "bat",
}

MAX_BYTES = 900 * 1024       # ملف أكبر من كده بيتخطى (مش كود بنكتبه بإيدينا)
MAX_ANALYZE_LINES = 6000     # بنحلل أول ٦٠٠٠ سطر من الملفات العملاقة

SEV_ORDER = {"error": 0, "warn": 1, "note": 2}

SEV_LABEL = {
    "error": "هيفشل",
    "warn": "غالبًا غلط",
    "note": "خد بالك",
}

# ----------------------------------------------------------------------------
# أدوات صغيرة
# ----------------------------------------------------------------------------

AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def ar_num(n):
    """أرقام عربية-هندية بتتقرا أسهل وسط الكلام العربي."""
    try:
        return str(n).translate(AR_DIGITS)
    except Exception:
        return str(n)


def ar_word(n, one, two, few, many=None):
    """صيغة العدد بالمصري: ١ قيمة، قيمتين، ٣ قيم، ١١ قيمة."""
    if n == 1:
        return one
    if n == 2:
        return two
    if 3 <= n <= 10:
        return "%s %s" % (ar_num(n), few)
    return "%s %s" % (ar_num(n), many or one)


def read_text(path):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except Exception:
        try:
            with io.open(path, "r", encoding="cp1256", errors="replace") as f:
                return f.read()
        except Exception:
            return None


def line_of(text, index):
    return text.count("\n", 0, index) + 1


def is_probably_minified(text):
    lines = text.split("\n")
    if not lines:
        return False
    sample = lines[:200]
    avg = sum(len(l) for l in sample) / float(max(1, len(sample)))
    return avg > 400


def short(s, n=90):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def rel_posix(path):
    return path.replace(os.sep, "/")


# ----------------------------------------------------------------------------
# قراءة المشروع
# ----------------------------------------------------------------------------

class FileInfo(object):
    def __init__(self, rel, abspath, lang, text):
        self.rel = rel
        self.abspath = abspath
        self.lang = lang
        self.text = text or ""
        self.lines = self.text.count("\n") + 1 if self.text else 0
        self.third_party = False
        self.truncated = False
        self.note = None

    @property
    def code_lines(self):
        n = 0
        for line in self.text.split("\n"):
            s = line.strip()
            if not s:
                continue
            if s.startswith("//") or s.startswith("#") or s.startswith("*") or s.startswith("/*"):
                continue
            n += 1
        return n


class Project(object):
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.name = os.path.basename(self.root.rstrip(os.sep)) or "project"
        self.files = []            # FileInfo
        self.by_rel = {}
        self.skipped_dirs = []
        self.problems = []         # dicts
        self.map = None
        self.meta = {}             # package.json / pyproject / index.html info
        self.started = None

    def add_problem(self, sev, rel, line, title, why="", fix="", rule=""):
        self.problems.append({
            "sev": sev,
            "file": rel,
            "line": line,
            "title": title,
            "why": why,
            "fix": fix,
            "rule": rule,
        })

    def code_files(self):
        return [f for f in self.files if not f.third_party]


def scan(root, max_files=1200):
    proj = Project(root)
    if not os.path.isdir(proj.root):
        raise SystemExit("مش لاقي الفولدر ده: %s" % root)
    count = 0
    for dirpath, dirnames, filenames in os.walk(proj.root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in SKIP_DIRS and not d.startswith("."))
        for d in dirnames:
            pass
        for fn in sorted(filenames):
            if fn.startswith(".") and fn not in (".env", ".gitignore"):
                continue
            if fn in SKIP_FILES:
                continue
            ext = os.path.splitext(fn)[1].lower()
            lang = LANG_BY_EXT.get(ext)
            if not lang:
                continue
            ap = os.path.join(dirpath, fn)
            rel = rel_posix(os.path.relpath(ap, proj.root))
            try:
                size = os.path.getsize(ap)
            except OSError:
                continue
            if size > MAX_BYTES:
                continue
            text = read_text(ap)
            if text is None:
                continue
            fi = FileInfo(rel, ap, lang, text)
            if is_probably_minified(text):
                fi.third_party = True
            if fi.lines > MAX_ANALYZE_LINES:
                fi.text = "\n".join(fi.text.split("\n")[:MAX_ANALYZE_LINES])
                fi.truncated = True
            proj.files.append(fi)
            proj.by_rel[rel] = fi
            count += 1
            if count >= max_files:
                proj.meta["truncated_scan"] = True
                break
        if count >= max_files:
            break
    # .env لو موجود ومش متسجل في .gitignore
    envp = os.path.join(proj.root, ".env")
    if os.path.isfile(envp):
        text = read_text(envp) or ""
        gi = os.path.join(proj.root, ".gitignore")
        ignored = False
        if os.path.isfile(gi):
            ignored = ".env" in (read_text(gi) or "")
        fi = FileInfo(".env", envp, "env", text)
        proj.files.append(fi)
        proj.by_rel[".env"] = fi
        proj.meta["env_file"] = {"ignored": ignored}
    return proj


# ----------------------------------------------------------------------------
# أسرار في الكود
# ----------------------------------------------------------------------------

SECRET_PATTERNS = [
    (r"\bsk-[A-Za-z0-9_\-]{20,}", "مفتاح OpenAI/Anthropic شكله حقيقي"),
    (r"\bsk-ant-[A-Za-z0-9_\-]{20,}", "مفتاح Anthropic"),
    (r"\bAIza[0-9A-Za-z_\-]{35}", "مفتاح Google API"),
    (r"\bghp_[A-Za-z0-9]{30,}", "توكن GitHub"),
    (r"\bgithub_pat_[A-Za-z0-9_]{30,}", "توكن GitHub"),
    (r"\bxox[baprs]-[A-Za-z0-9\-]{10,}", "توكن Slack"),
    (r"\bAKIA[0-9A-Z]{16}\b", "مفتاح AWS"),
    (r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}", "JWT (توكن دخول)"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "مفتاح خاص (private key)"),
    (r"\b(postgres|postgresql|mysql|mongodb\+srv|mongodb|redis)://[^\s'\"<>]{0,40}:[^\s'\"<>@]{3,}@", "رابط قاعدة بيانات فيه باسورد"),
]

SECRET_ASSIGN = re.compile(
    r"""(?ix)
    \b(api[_-]?key|apikey|secret[_-]?key|secret|access[_-]?token|auth[_-]?token|
       token|password|passwd|pwd|service[_-]?role[_-]?key|private[_-]?key)\b
    \s*[:=]\s*
    (['"])([^'"\n]{10,})\2
    """
)

SECRET_PLACEHOLDER = re.compile(
    r"(?i)(your|xxx+|\.\.\.|<|\$\{|process\.env|os\.environ|changeme|example|placeholder|"
    r"my[_-]?key|dummy|test|sample|redacted|\*\*\*)"
)


def find_secrets(proj):
    for fi in proj.code_files():
        if fi.lang not in ("py", "js", "html", "json", "bat", "env", "css"):
            continue
        text = fi.text
        if not text:
            continue
        for lineno, line in enumerate(text.split("\n"), 1):
            if len(line) > 4000:
                continue
            for pat, label in SECRET_PATTERNS:
                m = re.search(pat, line)
                if m and not SECRET_PLACEHOLDER.search(m.group(0)):
                    proj.add_problem(
                        "error", fi.rel, lineno,
                        "فيه %s مكتوب في الكود على المكشوف" % label,
                        "أي حد يشوف الملف ده (أو الريبو لو اترفع على GitHub) يقدر يستخدمه ويحسب على حسابك.",
                        "شيله من الكود وحطّه في ملف .env، واقرا القيمة من os.environ (بايثون) أو process.env (جافاسكريبت). ولو المفتاح ده اتشحن قبل كده، اعمل واحد جديد واقفل القديم.",
                        "secret",
                    )
                    break
            else:
                m = SECRET_ASSIGN.search(line)
                if m and not SECRET_PLACEHOLDER.search(m.group(3)):
                    proj.add_problem(
                        "error", fi.rel, lineno,
                        "فيه باسورد/توكن مكتوب في الكود: %s" % m.group(1),
                        "ده سر مش المفروض يبقى جوه ملفات المشروع.",
                        "نقله لـ .env واقرا القيمة من environment variable.",
                        "secret",
                    )


# ----------------------------------------------------------------------------
# بايثون: تحليل بالـ AST
# ----------------------------------------------------------------------------

PY_DUNDERS = {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
    "__builtins__", "__dict__", "__class__", "__annotations__", "__qualname__",
    "__module__", "__all__", "__path__", "__version__", "__author__", "__slots__",
    "__debug__", "__import__", "__metaclass__", "__match_args__",
}
PY_BUILTIN_NAMES = set(dir(builtins)) | PY_DUNDERS

STDLIB_FALLBACK = set("""
abc argparse array ast asyncio atexit base64 binascii bisect builtins bz2 calendar cgi cmath cmd
code codecs collections colorsys concurrent configparser contextlib copy copyreg csv ctypes curses
datetime dbm decimal difflib dis doctest email encodings enum errno faulthandler fcntl filecmp
fileinput fnmatch formatter fractions ftplib functools gc getopt getpass gettext glob grp gzip hashlib
heapq hmac html http idlelib imaplib imghdr importlib inspect io ipaddress itertools json keyword
lib2to3 linecache locale logging lzma mailbox mailcap marshal math mimetypes mmap modulefinder msilib
multiprocessing netrc nis nntplib numbers operator optparse os ossaudiodev parser pathlib pdb pickle
pickletools pipes pkgutil platform plistlib poplib posix posixpath pprint profile pstats pty pwd
py_compile pyclbr pydoc queue quopri random re readline reprlib resource rlcompleter runpy sched
secrets select selectors shelve shlex shutil signal site smtpd smtplib sndhdr socket socketserver
spwd sqlite3 sre_compile sre_constants sre_parse ssl stat statistics string stringprep struct
subprocess sunau symtable sys sysconfig syslog tabnanny tarfile telnetlib tempfile termios textwrap
this threading time timeit tkinter token tokenize trace traceback tracemalloc tty turtle turtledemo
types typing unicodedata unittest urllib uu uuid venv warnings wave weakref webbrowser winreg winsound
wsgiref xdrlib xml xmlrpc zipapp zipfile zipimport zlib zoneinfo tomllib graphlib
""".split())

try:
    STDLIB = set(sys.stdlib_module_names)  # بايثون 3.10+
except AttributeError:
    STDLIB = STDLIB_FALLBACK


def py_sig(args, drop_first=False):
    pos = list(getattr(args, "posonlyargs", [])) + list(args.args)
    if drop_first and pos:
        pos = pos[1:]
    defaults = list(args.defaults)
    min_pos = len(pos) - len(defaults)
    return {
        "pos": [a.arg for a in pos],
        "min": max(0, min_pos),
        "max": None if args.vararg else len(pos),
        "kwonly": set(a.arg for a in args.kwonlyargs),
        "kwonly_req": set(a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is None),
        "vararg": bool(args.vararg),
        "kwarg": bool(args.kwarg),
        "all_names": set([a.arg for a in pos]) | set(a.arg for a in args.kwonlyargs),
    }


def sig_str(sig):
    parts = []
    for i, p in enumerate(sig["pos"]):
        parts.append(p if i >= sig["min"] else p + "=")
    if sig["vararg"]:
        parts.append("*")
    return ", ".join(parts)


def call_check(sig, call, label):
    """بيرجّع رسالة غلط لو الاستدعاء مستحيل يشتغل، وإلا None."""
    if any(isinstance(a, ast.Starred) for a in call.args):
        return None
    if any(k.arg is None for k in call.keywords):
        return None
    npos = len(call.args)
    kwnames = [k.arg for k in call.keywords if k.arg]
    if sig["max"] is not None and npos > sig["max"]:
        return "%s بتاخد %s، وانت باعتلها %s" % (
            label, ar_word(sig["max"], "قيمة واحدة", "قيمتين", "قيم", "قيمة"), ar_num(npos))
    for k in kwnames:
        if k not in sig["all_names"] and not sig["kwarg"]:
            return "%s مفيهاش باراميتر اسمه %s" % (label, k)
    provided = set(kwnames)
    have_pos = set(sig["pos"][:npos])
    missing = [p for p in sig["pos"][: sig["min"]] if p not in provided and p not in have_pos]
    missing += [p for p in sig["kwonly_req"] if p not in provided]
    if missing:
        return "%s ناقصها %s" % (label, "، ".join(missing))
    return None


class PyFunc(object):
    def __init__(self, node, kind="function", cls=None):
        self.name = node.name
        self.kind = kind              # function / method
        self.cls = cls
        self.line = getattr(node, "lineno", 0)
        self.end_line = getattr(node, "end_lineno", self.line) or self.line
        self.is_async = isinstance(node, ast.AsyncFunctionDef)
        self.decorators = []
        for d in node.decorator_list:
            try:
                self.decorators.append(ast.unparse(d) if hasattr(ast, "unparse") else "")
            except Exception:
                self.decorators.append("")
        self.doc = (ast.get_docstring(node) or "").strip()
        self.args = [a.arg for a in (list(getattr(node.args, "posonlyargs", [])) + list(node.args.args))]
        if kind == "method" and self.args:
            self.args = self.args[1:]
        self.sig = py_sig(node.args, drop_first=(kind == "method"))
        self.body_lines = self.end_line - self.line + 1

    @property
    def simple_dec(self):
        return all((not d) or d.split("(")[0].strip() in ("staticmethod", "classmethod", "property", "abstractmethod") for d in self.decorators)


class PyClass(object):
    def __init__(self, node):
        self.name = node.name
        self.line = getattr(node, "lineno", 0)
        self.end_line = getattr(node, "end_lineno", self.line) or self.line
        self.bases = []
        for b in node.bases:
            try:
                self.bases.append(ast.unparse(b) if hasattr(ast, "unparse") else "")
            except Exception:
                self.bases.append("?")
        self.doc = (ast.get_docstring(node) or "").strip()
        self.methods = [PyFunc(n, "method", self.name) for n in node.body
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]

    @property
    def body_lines(self):
        return self.end_line - self.line + 1


class PyModule(object):
    def __init__(self, fi):
        self.fi = fi
        self.rel = fi.rel
        self.tree = None
        self.error = None
        self.doc = ""
        self.imports = []      # dicts: module, names, level, line, alias
        self.classes = []
        self.functions = []
        self.assigns = []
        self.main_guard = False
        self.top_names = set()
        self.calls = []        # dicts: name, npos, kw, line, stmt_level, in_async
        self.star_import = False
        self.dynamic = False
        self.secrets_skip = False
        self.parse()

    def parse(self):
        src = self.fi.text
        try:
            self.tree = ast.parse(src)
        except SyntaxError as e:
            self.error = {"line": e.lineno or 0, "msg": e.msg or "خطأ في الصياغة"}
            return
        except Exception as e:
            self.error = {"line": 0, "msg": str(e)}
            return
        self.doc = (ast.get_docstring(self.tree) or "").strip()
        t = self.tree
        self.dynamic = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("exec", "eval", "globals", "locals", "vars", "setattr")
            for n in ast.walk(t)
        )
        stack = [(n, False, False) for n in t.body]
        while stack:
            node, type_only, optional = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f = PyFunc(node)
                self.functions.append(f)
                self.top_names.add(f.name)
            elif isinstance(node, ast.ClassDef):
                c = PyClass(node)
                self.classes.append(c)
                self.top_names.add(c.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self._imp(node, type_only, optional)
            elif isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        self.assigns.append((tgt.id, node.lineno))
                        self.top_names.add(tgt.id)
                    elif isinstance(tgt, ast.Tuple):
                        for el in tgt.elts:
                            if isinstance(el, ast.Name):
                                self.assigns.append((el.id, node.lineno))
                                self.top_names.add(el.id)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                self.assigns.append((node.target.id, node.lineno))
                self.top_names.add(node.target.id)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None and isinstance(item.optional_vars, ast.Name):
                        self.top_names.add(item.optional_vars.id)
                stack.extend([(n, type_only, optional) for n in node.body])
            elif isinstance(node, ast.Try):
                stack.extend([(n, type_only, True) for n in node.body])
                stack.extend([(n, type_only, True) for n in node.orelse])
                stack.extend([(n, type_only, optional) for n in node.finalbody])
                for h in node.handlers:
                    stack.extend([(n, type_only, optional) for n in h.body])
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                if isinstance(node.target, ast.Name):
                    self.top_names.add(node.target.id)
                stack.extend([(n, type_only, optional) for n in node.body])
                stack.extend([(n, type_only, optional) for n in node.orelse])
            elif isinstance(node, ast.While):
                stack.extend([(n, type_only, optional) for n in node.body])
                stack.extend([(n, type_only, optional) for n in node.orelse])
            elif isinstance(node, ast.If):
                try:
                    test = ast.unparse(node.test) if hasattr(ast, "unparse") else ""
                except Exception:
                    test = ""
                if "__name__" in test and "__main__" in test:
                    self.main_guard = True
                tc = type_only or "TYPE_CHECKING" in test
                stack.extend([(n, tc, optional) for n in node.body])
                stack.extend([(n, tc, optional) for n in node.orelse])
        self.functions.sort(key=lambda f: f.line)
        self.classes.sort(key=lambda c: c.line)
        # استدعاءات
        stmt_calls = set(id(n.value) for n in ast.walk(t)
                         if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call))
        for n in ast.walk(t):
            if isinstance(n, ast.Call):
                fname = None
                if isinstance(n.func, ast.Name):
                    fname = n.func.id
                if fname:
                    self.calls.append({
                        "name": fname,
                        "npos": len(n.args),
                        "kw": [k.arg for k in n.keywords if k.arg],
                        "line": n.lineno,
                        "stmt_level": id(n) in stmt_calls,
                    })

    def _imp(self, node, type_only=False, optional=False):
        if isinstance(node, ast.Import):
            for a in node.names:
                self.imports.append({"module": a.name, "names": [], "level": 0,
                                     "line": node.lineno, "alias": a.asname,
                                     "type_only": type_only, "optional": optional})
                if a.asname:
                    self.top_names.add(a.asname)
                else:
                    self.top_names.add(a.name.split(".")[0])
        else:
            if node.level:
                mod = node.module or ""
            else:
                mod = node.module or ""
            names = [a.name for a in node.names]
            if names == ["*"]:
                self.star_import = True
            for a in node.names:
                self.top_names.add(a.asname or a.name)
            self.imports.append({"module": mod, "names": names, "level": node.level or 0,
                                 "line": node.lineno, "alias": None,
                                 "type_only": type_only, "optional": optional})

    @property
    def module_name(self):
        p = self.rel[:-3] if self.rel.endswith(".py") else self.rel
        return p.replace("/", ".")


def analyze_python(proj, mods):
    """كل فحوصات بايثون على مستوى المشروع."""
    # ---- جداول الدوال والكلاسات
    func_table = {}     # name -> (module_rel, sig)
    class_table = {}    # name -> (module_rel, PyClass)
    async_names = set()
    for m in mods:
        for f in m.functions:
            if f.simple_dec:
                func_table.setdefault(f.name, (m.rel, f.sig))
            if f.is_async:
                async_names.add(f.name)
        for c in m.classes:
            class_table.setdefault(c.name, (m.rel, c))
            for meth in c.methods:
                if meth.is_async:
                    async_names.add(meth.name)

    module_index = {}
    for m in mods:
        r = m.rel[:-3] if m.rel.endswith(".py") else m.rel
        parts = r.split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        for start in (0, 1):
            if start and parts[0] not in ("src", "lib", "app", "python"):
                continue
            nm = ".".join(parts[start:])
            if nm:
                module_index.setdefault(nm, m.rel)

    pkg_index = {}
    for m in mods:
        parts = m.rel.replace("\\", "/").split("/")
        if parts[-1] == "__init__.py" and len(parts) > 1:
            pkg_index.setdefault(parts[-2], m.rel)
        else:
            pkg_index.setdefault(parts[-1][:-3], m.rel)
    local_py = {}
    for m in mods:
        local_py[m.rel] = m
        local_py[m.module_name] = m
        local_py[m.module_name.split(".")[-1]] = m

    for m in mods:
        fi = m.fi
        optional_roots = set(i["module"].split(".")[0] for i in m.imports if i.get("optional") and i["module"])
        if m.error:
            proj.add_problem(
                "error", m.rel, m.error["line"],
                "الملف ده مش هيتقرا أصلاً — خطأ في الصياغة: %s" % short(m.error["msg"], 120),
                "بايثون مش عارف يفهم السطر ده، فالمشروع كله هيقف لو الملف ده اتحمّل.",
                "بص على السطر ده، غالبًا ناقص قوس أو نقطتين (:) أو مسافة (indent) زيادة.",
                "py-syntax")
            continue

        # ---- أسماء مش معرّفة
        if not m.star_import and not m.dynamic:
            bound = set(m.top_names)
            for n in ast.walk(m.tree):
                if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                    bound.add(n.id)
                elif isinstance(n, ast.arg):
                    bound.add(n.arg)
                elif isinstance(n, ast.alias):
                    bound.add((n.asname or n.name).split(".")[0])
                elif isinstance(n, ast.ExceptHandler) and n.name:
                    bound.add(n.name)
                elif isinstance(n, (ast.Global, ast.Nonlocal)):
                    bound.update(n.names)
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    bound.add(n.name)
                else:
                    for attr in ("name", "rest"):
                        v = getattr(n, attr, None)
                        if isinstance(v, str) and n.__class__.__name__.startswith("Match"):
                            bound.add(v)
            seen = set()
            for n in ast.walk(m.tree):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                    if n.id in bound or n.id in PY_BUILTIN_NAMES:
                        continue
                    if (n.id, n.lineno) in seen:
                        continue
                    seen.add((n.id, n.lineno))
                    proj.add_problem(
                        "error", m.rel, n.lineno,
                        "بيستخدم %s وهي مش معرّفة في أي حتة في الملف" % n.id,
                        "بايثون مش هيعرف يجيب القيمة دي، وهيرمي NameError أول ما السطر ده يتنفّذ.",
                        "يا إما كتبتها غلط (تأكد من الحروف)، يا إما نسيت تعرّفها فوق: %s = ... أو تجيبها بـ import." % n.id,
                        "py-undefined")
                    if len(seen) > 12:
                        break

        # ---- الاستيراد
        for imp in m.imports:
            mod = imp["module"]
            line = imp["line"]
            if imp["level"]:
                target = _resolve_relative_py(m, mod, imp["level"], proj)
                if target is None:
                    proj.add_problem(
                        "error", m.rel, line,
                        "بيستورد من ملف مش موجود: %s" % (("." * imp["level"]) + mod),
                        "الاستيراد النسبي ده بيشاور على ملف جوانب الملف الحالي وهو مش موجود.",
                        "اتأكد من اسم الملف والمسار، أو غيّر الاستيراد للمسار الصح.",
                        "py-import")
                else:
                    _check_from_names(proj, m, imp, target, local_py, module_index)
                continue
            root = mod.split(".")[0]
            if not root:
                continue
            if imp.get("type_only") or root in ("_typeshed", "__future__"):
                continue
            if root in STDLIB:
                continue
            if mod in module_index:
                _check_from_names(proj, m, imp, module_index[mod], local_py, module_index)
                continue
            local = _find_local_py_module(m, root, proj)
            if local is not None:
                _check_from_names(proj, m, imp, local.rel, local_py, module_index)
                continue
            if root in pkg_index:
                continue
            if _installed(root):
                continue
            if imp.get("optional") or root in optional_roots:
                continue
            sev = "note" if _low_priority_path(m.rel) else "error"
            if sev == "note":
                if root in proj.meta.setdefault("noted_libs", set()):
                    continue
                proj.meta["noted_libs"].add(root)
            proj.add_problem(
                sev, m.rel, line,
                "بيستورد مكتبة %s وهي مش متسطّبة على الجهاز" % root,
                "أول ما تشغّل الملف ده هيقف بـ ModuleNotFoundError، مهما كان باقي الكود صح.",
                "سطّبها الأول:  pip install %s   — ولو مش عايزها خالص، شيل سطر الاستيراد." % root,
                "py-import")

        # ---- الاستدعاءات: عدد القيم + await
        for call in m.calls:
            name = call["name"]
            if name in func_table and func_table[name][0] == m.rel:
                sig = func_table[name][1]
                err = call_check(sig, _CallShim(call), "الدالة %s" % name)
                if err:
                    proj.add_problem(
                        "error", m.rel, call["line"], err,
                        "العدد اللي في تعريف الدالة مش هو اللي انت باعته، فبايثون هيرمي TypeError.",
                        "يا إما تعدّل الاستدعاء، يا إما تعدّل تعريف %s وتضيف قيمة افتراضية." % name,
                        "py-args")
            if name in async_names and call.get("stmt_level"):
                proj.add_problem(
                    "warn", m.rel, call["line"],
                    "بينادي %s وهي async من غير await" % name,
                    "الدالة دي بترجّع حاجة لازم تستنى (await) أو تتحط في asyncio.create_task؛ من غير كده الكود جواها ممكن ميتنفّذش أصلاً.",
                    "حط await قبلها:  await %s(...)  — ولو انت جوه دالة عادية، لازم الدالة اللي بتناديها تبقى async هي كمان." % name,
                    "py-await")

        # ---- open("ملف")
        for n in ast.walk(m.tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("open",):
                if len(n.args) == 1 and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                    path = n.args[0].value
                    if _looks_like_local_path(path):
                        cand = [os.path.join(os.path.dirname(fi.abspath), path),
                                os.path.join(proj.root, path)]
                        if not any(os.path.exists(c) for c in cand):
                            proj.add_problem(
                                "warn", m.rel, n.lineno,
                                "بيفتح ملف \"%s\" وهو مش موجود في المشروع" % path,
                                "لو الملف ده مش بيتعمل وقت التشغيل، الكود هيفشل بـ FileNotFoundError.",
                                "اتأكد من المسار. لو الملف بيتعمل وقت التشغيل، متعملش حاجة — الأداة مش متأكدة.",
                                "py-open")


class _CallShim(object):
    """بيدّي نفس الشكل اللي call_check محتاجه من غير AST."""

    def __init__(self, d):
        self.args = [None] * d["npos"]
        self.keywords = [type("K", (), {"arg": k, "value": None}) for k in d["kw"]]


def _low_priority_path(rel):
    return any(rel.startswith(x) for x in ("docs/", "examples/", "example/", "scripts/", "tools/",
                                          "benchmarks/", "tests/", "test/"))


def _looks_like_local_path(p):
    if not p or len(p) > 120:
        return False
    if p.startswith(("/", "~", "\\\\")) or re.match(r"^[A-Za-z]:[\\/]", p):
        return False
    if any(ch in p for ch in "{}%") or "\n" in p:
        return False
    if p.startswith(("http://", "https://")):
        return False
    return bool(re.search(r"\.[A-Za-z0-9]{1,5}$", p)) or "/" in p


_INSTALLED_CACHE = {}


def _installed(root):
    if root in _INSTALLED_CACHE:
        return _INSTALLED_CACHE[root]
    ok = False
    try:
        import importlib.util
        ok = importlib.util.find_spec(root) is not None
    except Exception:
        ok = False
    _INSTALLED_CACHE[root] = ok
    return ok


def _find_local_py_module(m, root, proj):
    base = os.path.dirname(m.rel)
    cands = []
    for d in (base, ""):
        cands.append(rel_posix(os.path.join(d, root + ".py")) if d else root + ".py")
        cands.append(rel_posix(os.path.join(d, root, "__init__.py")) if d else root + "/__init__.py")
    for c in cands:
        c = c.lstrip("/")
        if c in proj.by_rel:
            return proj.by_rel[c]
    return None


def _resolve_relative_py(m, mod, level, proj=None):
    base = os.path.dirname(m.rel)
    for _ in range(max(0, level - 1)):
        base = os.path.dirname(base)
    if not mod:
        p = rel_posix(os.path.join(base, "__init__.py"))
        cands = [p]
    else:
        p = rel_posix(os.path.join(base, mod.replace(".", "/") + ".py"))
        p2 = rel_posix(os.path.join(base, mod.replace(".", "/"), "__init__.py"))
        cands = [p, p2]
    for c in cands:
        c = c.lstrip("/")
        if proj is not None and c in proj.by_rel:
            return c
        if proj is not None and os.path.exists(os.path.join(proj.root, c)):
            return c
    return None


def _check_from_names(proj, m, imp, target_rel, local_py, module_index=None):
    names = [n for n in imp["names"] if n and n != "*"]
    if not names:
        return
    if not imp.get("module"):
        # from . import submodule  →  دي باكدجات مش أسماء جوه الملف
        return
    tgt = local_py.get(target_rel) or local_py.get(target_rel.replace("/", ".").replace(".py", "").split(".")[-1])
    if tgt is None or tgt.error:
        return
    for n in names:
        if module_index and (imp.get("module") + "." + n) in module_index:
            continue
        if n not in tgt.top_names:
            proj.add_problem(
                "error", m.rel, imp["line"],
                "بيستورد %s من %s وهي مش موجودة هناك" % (n, target_rel),
                "الملف التاني مش فيه حاجة بالاسم ده، فالاستيراد هيفشل قبل ما أي كود يشتغل.",
                "افتح %s وشوف الاسم الحقيقي (ممكن تكون كتبته غلط، أو الاسم اتغير)." % target_rel,
                "py-import-name")


# ----------------------------------------------------------------------------
# جافاسكريبت: تحليل بالأنماط (من غير ما ننفّذ أي حاجة)
# ----------------------------------------------------------------------------

JS_GLOBALS = set("""
console document window globalThis self top parent navigator location history screen performance
fetch XMLHttpRequest WebSocket EventSource Worker SharedWorker ServiceWorker Blob File FileReader
FormData Headers Request Response URL URLSearchParams TextEncoder TextDecoder AbortController
setTimeout setInterval clearTimeout clearInterval requestAnimationFrame cancelAnimationFrame
queueMicrotask structuredClone atob btoa crypto Math JSON Object Array String Number Boolean Symbol
BigInt Date RegExp Error TypeError RangeError SyntaxError Promise Map Set WeakMap WeakSet Proxy Reflect
Intl parseInt parseFloat isNaN isFinite encodeURIComponent decodeURIComponent encodeURI decodeURI
eval alert confirm prompt localStorage sessionStorage indexedDB caches customElements
Audio AudioContext webkitAudioContext Image Option Event CustomEvent KeyboardEvent MouseEvent
TouchEvent PointerEvent WheelEvent DragEvent ClipboardEvent HTMLElement HTMLCanvasElement
CanvasRenderingContext2D WebGLRenderingContext WebGL2RenderingContext OffscreenCanvas
ResizeObserver IntersectionObserver MutationObserver PerformanceObserver ImageData ImageBitmap
createImageBitmap DOMParser Node NodeList Element EventTarget CSS MediaQueryList
ArrayBuffer SharedArrayBuffer DataView Int8Array Uint8Array Uint8ClampedArray Int16Array Uint16Array
Int32Array Uint32Array Float32Array Float64Array BigInt64Array BigUint64Array Float16Array
WeakRef FinalizationRegistry Atomics WebAssembly TextDecoderStream TransformStream ReadableStream
WritableStream Notification Geolocation DeviceOrientationEvent Gamepad AudioBuffer AudioBufferSourceNode
GainNode OscillatorNode BiquadFilterNode MediaStream MediaStreamTrack RTCPeerConnection
XMLSerializer XPathResult FileSystemHandle Clipboard DragEvent Touch RequestIdleCallback
require module exports process __dirname __filename Buffer global setImmediate clearImmediate
THREE MediaPipe vision GestureRecognizer HandLandmarker FilesetResolver drawConnectors drawLandmarks
$ $$ jQuery axios _ React ReactDOM Vue angular gsap io Chart
if for while switch catch function return typeof new await yield delete void in of instanceof do else
try finally throw case default break continue let const var class extends import export super this
async static get set from as with debugger
""".split())

NODE_BUILTINS = set("""
assert buffer child_process cluster console constants crypto dgram dns domain events fs http http2 https
module net os path perf_hooks process punycode querystring readline repl stream string_decoder timers
tls tty url util v8 vm worker_threads zlib electron
""".split())

RE_IMPORT_FROM = re.compile(r"\bimport\s+([^;'\"()]*?)\s+from\s*(['\"])([^'\"\n]+)\2")
RE_IMPORT_BARE = re.compile(r"\bimport\s*(['\"])([^'\"\n]+)\1")
RE_REQUIRE = re.compile(r"\brequire\s*\(\s*(['\"])([^'\"\n]+)\1\s*\)")
RE_DYN_IMPORT = re.compile(r"\bimport\s*\(\s*(['\"])([^'\"\n]+)\1\s*\)")
RE_EXPORT_FUNC = re.compile(r"\bexport\s+(?:async\s+)?function\s*\*?\s*(\w+)")
RE_EXPORT_CLASS = re.compile(r"\bexport\s+(?:default\s+)?class\s+(\w+)")
RE_EXPORT_VAR = re.compile(r"\bexport\s+(?:const|let|var)\s+(\w+)")
RE_EXPORT_LIST = re.compile(r"\bexport\s*\{([^}]*)\}")
RE_EXPORT_DEFAULT = re.compile(r"\bexport\s+default\b")
RE_EXPORT_STAR = re.compile(r"\bexport\s*\*\s*from")
RE_FUNC = re.compile(r"\bfunction\s*\*?\s*(\w+)\s*\(")
RE_CLASS = re.compile(r"\bclass\s+(\w+)")
RE_ARROW = re.compile(r"\b(?:const|let|var)\s+(\w+)\s*=\s*(async\s*)?(?:function\s*\*?\s*\w*\s*)?(?:\([^)]*\)|\w+)\s*=>")
RE_VAR = re.compile(r"\b(?:const|let|var)\s+(\w+)\s*=")
RE_ASYNC_FN = re.compile(r"\basync\s+(?:function\s*\*?\s*)?(\w+)\s*\(")
RE_CALLNAME = re.compile(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(")
RE_GETEL = re.compile(r"getElementById\s*\(\s*['\"]([^'\"\n]+)['\"]")
RE_QSEL_ID = re.compile(r"querySelector(?:All)?\s*\(\s*['\"]#([^'\"\n]+)['\"]")
RE_ANY_ID = re.compile(r"""\bid\s*=\s*\\?["']([\w\-:.]+)""")
RE_HTML_REF = re.compile(r"""\b(?:src|href)\s*=\s*["']([^"'\n]+)["']""")
RE_HTML_SCRIPT = re.compile(r"""<script\b[^>]*\bsrc\s*=\s*["']([^"'\n]+)["']""", re.I)


JS_PARAM_RXS = [
    re.compile(r"\bfunction\s*\*?\s*\w*\s*\(([^)]*)\)"),
    re.compile(r"\(([^)]*)\)\s*=>"),
    re.compile(r"^[ \t]*(?:async\s+)?(?:get\s+|set\s+|static\s+)*\w+\s*\(([^)]*)\)\s*\{", re.M),
    re.compile(r"\bcatch\s*\(([^)]*)\)"),
    re.compile(r"\bfor\s*\(\s*(?:const|let|var)\s+([\w\s,]+?)\s+(?:of|in)\b"),
]


def mask_js(src):
    """بيرجّع (نص من غير تعليقات، نص من غير تعليقات ولا محتوى نصوص، ليستة النصوص)."""
    n = len(src)
    masked = list(src)
    bare = list(src)
    strings = []
    i = 0
    while i < n:
        c = src[i]
        if c in "\"'":
            q = c
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == q:
                    break
                if src[j] == "\n":
                    break
                j += 1
            strings.append(src[i + 1:j])
            for k in range(i + 1, min(j, n)):
                bare[k] = " "
            i = j + 1
        elif c == "`":
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "`":
                    break
                j += 1
            strings.append(src[i + 1:j])
            for k in range(i + 1, min(j, n)):
                if bare[k] != "\n":
                    bare[k] = " "
            i = j + 1
        elif c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            if j < 0:
                j = n
            for k in range(i, j):
                masked[k] = " "
                bare[k] = " "
            i = j
        elif c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if masked[k] != "\n":
                    masked[k] = " "
                    bare[k] = " "
            i = j
        else:
            i += 1
    return "".join(masked), "".join(bare), strings


class JsModule(object):
    def __init__(self, fi):
        self.fi = fi
        self.rel = fi.rel
        self.src = fi.text
        self.masked, self.bare, self.strings = mask_js(fi.text)
        self.imports = []     # dict: source, kind, names(list), default, ns, line
        self.exports = set()
        self.has_default = False
        self.star_export = False
        self.funcs = []       # dict: name, line, kind, async
        self.classes = []
        self.vars = []
        self.calls = []       # dict: name, line
        self.queried_ids = []
        self.is_module = bool(re.search(r"\b(import|export)\b", self.bare))
        self._extract()

    def line_at(self, idx):
        return self.masked.count("\n", 0, idx) + 1

    def _extract(self):
        for m in RE_IMPORT_FROM.finditer(self.masked):
            clause, src = m.group(1), m.group(3)
            names, default, ns = self._parse_clause(clause)
            self.imports.append({"source": src, "kind": "esm", "names": names,
                                 "default": default, "ns": ns, "line": self.line_at(m.start())})
        for m in RE_IMPORT_BARE.finditer(self.masked):
            if self.masked[max(0, m.start() - 6):m.start()].strip().endswith("from"):
                continue
            self.imports.append({"source": m.group(2), "kind": "esm-side", "names": [],
                                 "default": None, "ns": None, "line": self.line_at(m.start())})
        for m in RE_REQUIRE.finditer(self.masked):
            names, default, ns = self._parse_clause(self._clause_before(m.start()))
            self.imports.append({"source": m.group(2), "kind": "require", "names": names,
                                 "default": default, "ns": ns, "line": self.line_at(m.start())})
        for m in RE_DYN_IMPORT.finditer(self.masked):
            self.imports.append({"source": m.group(2), "kind": "dynamic", "names": [],
                                 "default": None, "ns": None, "line": self.line_at(m.start())})

        for rx in (RE_EXPORT_FUNC, RE_EXPORT_CLASS, RE_EXPORT_VAR):
            for m in rx.finditer(self.masked):
                self.exports.add(m.group(1))
        for m in RE_EXPORT_LIST.finditer(self.masked):
            for part in m.group(1).split(","):
                part = part.strip()
                if not part:
                    continue
                if " as " in part:
                    part = part.split(" as ")[-1].strip()
                self.exports.add(part)
        if RE_EXPORT_DEFAULT.search(self.masked):
            self.has_default = True
        if RE_EXPORT_STAR.search(self.masked):
            self.star_export = True

        seen = set()
        for m in RE_FUNC.finditer(self.masked):
            name = m.group(1)
            line = self.line_at(m.start())
            pre = self.masked[max(0, m.start() - 40):m.start()]
            is_async = bool(re.search(r"async\s*$", pre))
            self.funcs.append({"name": name, "line": line, "kind": "function", "async": is_async})
            seen.add((name, line))
        for m in RE_ARROW.finditer(self.masked):
            name = m.group(1)
            line = self.line_at(m.start())
            self.funcs.append({"name": name, "line": line, "kind": "arrow",
                               "async": bool(m.group(2))})
            seen.add((name, line))
        for m in RE_CLASS.finditer(self.masked):
            self.classes.append({"name": m.group(1), "line": self.line_at(m.start())})
        for m in RE_VAR.finditer(self.masked):
            self.vars.append({"name": m.group(1), "line": self.line_at(m.start())})
        for m in RE_ASYNC_FN.finditer(self.masked):
            line = self.line_at(m.start())
            if not any(f["name"] == m.group(1) and f["line"] == line for f in self.funcs):
                self.funcs.append({"name": m.group(1), "line": line, "kind": "function", "async": True})

        self.params = set()
        for rx in JS_PARAM_RXS:
            for m in rx.finditer(self.bare):
                for tok in re.findall(r"[A-Za-z_$][\w$]*", m.group(1)):
                    if tok not in ("of", "in", "const", "let", "var", "return", "new", "typeof"):
                        self.params.add(tok)

        for m in RE_CALLNAME.finditer(self.bare):
            name = m.group(1)
            # سطر بيبدأ بتعريف ميثود جوه كلاس:  place(x) {   ← مش استدعاء
            rest = self.bare[m.end():m.end() + 400]
            depth = 1
            j = 0
            while j < len(rest) and depth:
                if rest[j] == "(":
                    depth += 1
                elif rest[j] == ")":
                    depth -= 1
                j += 1
            after = rest[j:j + 40].lstrip()
            if after.startswith("{"):
                continue
            self.calls.append({"name": name, "line": self.line_at(m.start())})
        for m in RE_GETEL.finditer(self.masked):
            self.queried_ids.append((m.group(1), self.line_at(m.start())))
        for m in RE_QSEL_ID.finditer(self.masked):
            self.queried_ids.append((m.group(1), self.line_at(m.start())))

    def _clause_before(self, idx):
        head = self.masked[max(0, idx - 200):idx]
        m = re.search(r"(?:const|let|var)\s+([^=]+)=\s*$", head)
        return m.group(1) if m else ""

    @staticmethod
    def _parse_clause(clause):
        clause = (clause or "").strip()
        names = []
        default = None
        ns = None
        if not clause:
            return names, default, ns
        m = re.search(r"\{([^}]*)\}", clause)
        if m:
            for part in m.group(1).split(","):
                part = part.strip()
                if not part:
                    continue
                if " as " in part:
                    part = part.split(" as ")[0].strip()
                names.append(part)
        m = re.search(r"\*\s+as\s+(\w+)", clause)
        if m:
            ns = m.group(1)
        head = clause.split("{")[0].replace("*", " ").replace(",", " ").strip()
        if head and re.match(r"^\w+$", head):
            default = head
        return names, default, ns

    def class_methods(self, name):
        m = re.search(r"\bclass\s+" + re.escape(name) + r"\b", self.bare)
        if not m:
            return []
        start = self.bare.find("{", m.end())
        if start < 0:
            return []
        depth = 0
        end = len(self.bare)
        for i in range(start, len(self.bare)):
            ch = self.bare[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        body = self.masked[start:end]
        base = self.line_at(start)
        out = []
        for mm in re.finditer(r"\n[ \t]*(?:async\s+)?(?:static\s+)?(?:get\s+|set\s+)?#?([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{", body):
            nm = mm.group(1)
            if nm in ("if", "for", "while", "switch", "catch", "return", "function", "super"):
                continue
            out.append({"name": nm, "line": base + body.count("\n", 0, mm.start()),
                        "async": "async" in body[max(0, mm.start() - 12):mm.start()]})
        return out

    @property
    def declared(self):
        s = set(getattr(self, "params", set()))
        s |= set(f["name"] for f in self.funcs)
        s |= set(c["name"] for c in self.classes)
        s |= set(v["name"] for v in self.vars)
        for imp in self.imports:
            for n in imp["names"]:
                s.add(n)
            if imp["default"]:
                s.add(imp["default"])
            if imp["ns"]:
                s.add(imp["ns"])
        return s


def resolve_js_path(proj, from_rel, spec):
    """بيحوّل './x.js' لمسار جوه المشروع، أو None لو مش موجود."""
    base = os.path.dirname(from_rel)
    p = os.path.normpath(os.path.join(base, spec)).replace(os.sep, "/")
    cands = [p]
    if not os.path.splitext(p)[1]:
        cands += [p + ".js", p + ".mjs", p + "/index.js", p + ".ts", p + ".jsx", p + ".tsx"]
    for c in cands:
        if c in proj.by_rel:
            return c
        if os.path.exists(os.path.join(proj.root, c)):
            return c
    return None


def analyze_js(proj, mods, html_ids, html_files):
    # أسماء معرّفة في المشروع كله (عشان منطلعش غلط على دالة معرّفة في ملف تاني)
    all_declared = set()
    for m in mods:
        all_declared |= m.declared
    async_fns = set()
    for m in mods:
        for f in m.funcs:
            if f["async"]:
                async_fns.add(f["name"])

    for m in mods:
        fi = m.fi
        for imp in m.imports:
            spec = imp["source"]
            if spec.startswith(("http://", "https://", "data:")):
                continue
            is_rel = spec.startswith((".", "/"))
            if is_rel:
                target = resolve_js_path(proj, m.rel, spec)
                if target is None:
                    proj.add_problem(
                        "error", m.rel, imp["line"],
                        "بيستورد ملف مش موجود: %s" % spec,
                        "المسار ده مش بيوصل لحاجة جوه المشروع، فالمتصفح/Node هيقف عند الملف ده (404).",
                        "اتأكد من اسم الملف وحروفه (كبير/صغير بيفرق على لينكس)، أو صحّح المسار.",
                        "js-import")
                    continue
                tgt = next((x for x in mods if x.rel == target), None)
                if tgt is not None and imp["kind"] in ("esm", "require"):
                    for n in imp["names"]:
                        if n not in tgt.exports and not tgt.star_export and not _is_ts_type(n):
                            proj.add_problem(
                                "error", m.rel, imp["line"],
                                "بيستورد %s من %s وهي مش متصدّرة من هناك" % (n, spec),
                                "الملف التاني مش بيعمل export للاسم ده، فالاستيراد بيرجع undefined.",
                                "يا إما تصدّرها في %s بـ export، يا إما تشيلها من الاستيراد." % spec,
                                "js-export")
                    if imp["default"] and not tgt.has_default and tgt.exports:
                        proj.add_problem(
                            "error", m.rel, imp["line"],
                            "بياخد default من %s وهي مش عاملة export default" % spec,
                            "الاستيراد الافتراضي بيرجع undefined لو الملف التاني مش فيه export default.",
                            "استخدم استيراد بالاسم: import { X } from '%s' — أو ضيف export default في الملف التاني." % spec,
                            "js-export")
            else:
                root = spec.split("/")[0]
                if root.startswith("node:"):
                    continue
                pkg = proj.meta.get("package_json") or {}
                deps = set(pkg.get("dependencies", {})) | set(pkg.get("devDependencies", {}))
                vendored = root in (proj.meta.get("importmap_specs") or set()) or bool(
                    [x for x in proj.files if os.path.basename(x.rel) in (root + ".module.js", root + ".min.js", root + ".js")])
                if deps and root not in deps and root not in NODE_BUILTINS and spec not in deps and not vendored:
                    proj.add_problem(
                        "note", m.rel, imp["line"],
                        "بيستخدم %s وهي مش مكتوبة في package.json" % root,
                        "الكود شغال عندك لأنها متسطّبة، لكن أي حد يعمل npm install من الأول مش هيلاقيها.",
                        "شغّل:  npm install %s  — أو ضيفها بإيدك في dependencies." % root,
                        "js-dep")

        # عناصر HTML مش موجودة
        for name, line in (m.queried_ids if html_files else []):
            if name in html_ids:
                continue
            if name in all_ids_seen(proj):
                continue
            proj.add_problem(
                "warn", m.rel, line,
                "بيدوّر على عنصر id=\"%s\" وهو مش موجود في أي HTML" % name,
                "getElementById بترجع null لما العنصر مش موجود، وأول .style أو .textContent بعدها هيرمي TypeError.",
                "اتأكد من الـ id في الـ HTML، أو حط حماية: if (!el) return;",
                "js-dom")

        # دالة async مش مستنياها
        for line_no, sline in enumerate(m.bare.split("\n"), 1):
            s = sline.strip()
            if not s:
                continue
            m2 = re.match(r"^(?:void\s+)?([A-Za-z_$][\w$]*)\s*\(", s)
            if not m2:
                continue
            nm = m2.group(1)
            if s.rstrip().endswith("{") or s.rstrip().endswith("=>"):
                continue
            if nm in async_fns and nm not in ("if", "for", "while", "switch", "catch"):
                if re.search(r"(await\s+|\.then\s*\(|return\s+|Promise\.all|createTask|new\s+)", s):
                    continue
                proj.add_problem(
                    "warn", m.rel, line_no,
                    "بينادي %s وهي async من غير await" % nm,
                    "الدالة بترجّع Promise؛ من غير await الكود اللي بعدها بيكمّل قبل ما هي تخلص، وأي غلط جواها بيضيع في الهوا.",
                    "حط await قبلها (والدالة اللي بتناديها لازم تكون async)، أو .catch() لو مش محتاج تستنى.",
                    "js-await")

        # بينادي دالة مش معرّفة
        if m.is_module:
            reported = set()
            for c in m.calls:
                nm = c["name"]
                if nm in all_declared or nm in JS_GLOBALS or nm in m.declared:
                    continue
                if nm in reported:
                    continue
                reported.add(nm)
                proj.add_problem(
                    "error", m.rel, c["line"],
                    "بينادي %s وهي مش معرّفة ولا مستوردة في الملف" % nm,
                    "الاسم ده مش موجود في أي ملف في المشروع، فهنالك ReferenceError: %s is not defined أول ما السطر يشتغل." % nm,
                    "اتأكد من الحروف: يا إما الاسم مكتوب غلط، يا إما نسيت تعمل import ليه من الملف اللي فيه.",
                    "js-undefined")
                if len(reported) > 8:
                    break


def _is_ts_type(n):
    return False


_ID_CACHE = {}


def all_ids_seen(proj):
    key = proj.root
    if key in _ID_CACHE:
        return _ID_CACHE[key]
    ids = set()
    for fi in proj.files:
        if fi.lang in ("html", "js"):
            for m in RE_ANY_ID.finditer(fi.text):
                ids.add(m.group(1))
    _ID_CACHE[key] = ids
    return ids


def analyze_html(proj, html_files, ids_out):
    for fi in html_files:
        for m in RE_HTML_REF.finditer(fi.text):
            ref = m.group(1).strip()
            if not ref or ref.startswith(("http://", "https://", "//", "data:", "#", "mailto:", "tel:", "javascript:")):
                continue
            if ref.startswith("{{") or "${" in ref:
                continue
            line = fi.text.count("\n", 0, m.start()) + 1
            base = os.path.dirname(fi.rel)
            p = os.path.normpath(os.path.join(base, ref.split("?")[0].split("#")[0])).replace(os.sep, "/")
            if p in proj.by_rel:
                continue
            if os.path.exists(os.path.join(proj.root, p)):
                continue
            proj.add_problem(
                "error", fi.rel, line,
                "الصفحة بتطلب ملف مش موجود: %s" % ref,
                "المتصفح هيطلب الملف ده ويلاقيه 404، فالصفحة هتطلع ناقصة أو الكود مش هيشتغل.",
                "اتأكد من المسار والاسم. الملفات بتتحسب من مكان ملف HTML نفسه.",
                "html-ref")


def analyze_json(proj):
    for fi in proj.files:
        if fi.lang != "json":
            continue
        try:
            json.loads(fi.text)
        except ValueError as e:
            line = getattr(e, "lineno", 0) or 0
            proj.add_problem(
                "error", fi.rel, line,
                "ملف JSON ده مكسور: %s" % short(str(e), 90),
                "أي حد بيقرا الملف ده (الكود أو npm) هيفشل، لأن فاصلة أو قوس ناقص.",
                "بص على السطر ده. الفاصلة الزيادة في آخر عنصر مش مسموحة في JSON.",
                "json")


# ----------------------------------------------------------------------------
# خريطة المشروع
# ----------------------------------------------------------------------------

def build_map(proj, py_mods, js_mods, html_files):
    edges = defaultdict(set)
    for m in js_mods:
        for imp in m.imports:
            if imp["source"].startswith((".", "/")):
                t = resolve_js_path(proj, m.rel, imp["source"])
                if t:
                    edges[m.rel].add(t)
    for m in py_mods:
        for imp in m.imports:
            tgt = None
            if imp["level"]:
                tgt = _resolve_relative_py(m, imp["module"], imp["level"], proj)
            elif imp["module"]:
                root = imp["module"].split(".")[0]
                local = _find_local_py_module(m, root, proj)
                if local is not None:
                    tgt = local.rel
            if tgt:
                edges[m.rel].add(tgt)
    for fi in html_files:
        for mm in RE_HTML_REF.finditer(fi.text):
            ref = mm.group(1).strip()
            if not ref or ref.startswith(("http", "//", "data:", "#", "mailto:", "tel:", "javascript:")):
                continue
            p = os.path.normpath(os.path.join(os.path.dirname(fi.rel), ref.split("?")[0].split("#")[0])).replace(os.sep, "/")
            if p in proj.by_rel:
                edges[fi.rel].add(p)

    incoming = defaultdict(set)
    for a, bs in edges.items():
        for b in bs:
            incoming[b].add(a)

    entries = []
    pkg = proj.meta.get("package_json")
    if pkg and pkg.get("main"):
        cand = os.path.normpath(pkg["main"]).replace(os.sep, "/")
        if cand in proj.by_rel:
            entries.append({"rel": cand, "label": "نقطة بداية التطبيق حسب package.json"})
    for fi in proj.files:
        if fi.rel.lower() in ("index.html", "public/index.html", "src/index.html", "app.html"):
            entries.append({"rel": fi.rel, "label": "الصفحة اللي بتفتح الأول"})
    for m in py_mods:
        if m.main_guard:
            entries.append({"rel": m.rel, "label": "بيشتغل لما تشغّل الملف ده"})
    bat = [fi.rel for fi in proj.files if fi.lang == "bat"]
    if not entries:
        code = [fi for fi in proj.code_files() if fi.lang in ("py", "js")]
        roots = [fi for fi in code if not incoming.get(fi.rel)]
        roots.sort(key=lambda f: -f.code_lines)
        for fi in roots[:3]:
            entries.append({"rel": fi.rel, "label": "أول ملف مفيش حاجة بتستدعيه (نقطة بداية محتملة)"})
    # منع التكرار
    seen = set()
    entries = [e for e in entries if not (e["rel"] in seen or seen.add(e["rel"]))]

    logic = [fi for fi in proj.code_files() if fi.lang in ("py", "js")]
    logic.sort(key=lambda f: -f.code_lines)
    return {
        "entries": entries,
        "edges": dict((k, sorted(v)) for k, v in edges.items()),
        "incoming": dict((k, sorted(v)) for k, v in incoming.items()),
        "top_logic": [{"rel": f.rel, "lines": f.code_lines} for f in logic[:6]],
        "launchers": bat,
    }


def render_tree(proj, mapdata, max_depth=3, max_children=14):
    lines = []

    def walk(rel, prefix, depth, seen):
        kids = mapdata["edges"].get(rel, [])
        kids = [k for k in kids if k in proj.by_rel]
        shown = kids[:max_children]
        for i, k in enumerate(shown):
            last = i == len(shown) - 1 and len(kids) <= max_children
            branch = "└─ " if last else "├─ "
            extra = ""
            fi = proj.by_rel.get(k)
            if fi and fi.lang in ("py", "js"):
                extra = "  (%s)" % ar_num(fi.code_lines)
            if k in seen:
                lines.append(prefix + branch + k + extra + "  ← رجع لنفسه")
                continue
            lines.append(prefix + branch + k + extra)
            if depth < max_depth:
                walk(k, prefix + ("   " if last else "│  "), depth + 1, seen | {k})
        if len(kids) > max_children:
            lines.append(prefix + "└─ ... و%s ملف كمان" % ar_num(len(kids) - max_children))

    for e in mapdata["entries"][:3]:
        fi = proj.by_rel.get(e["rel"])
        extra = "  (%s)" % ar_num(fi.code_lines) if fi else ""
        lines.append(e["rel"] + extra)
        walk(e["rel"], "", 1, {e["rel"]})
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# الشرح بالعربي
# ----------------------------------------------------------------------------

def split_name(name):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name or "")
    s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    return [w.lower() for w in s.split() if w]


VERBS = OrderedDict([
    (("init", "setup", "boot", "prepare", "ensure", "config", "configure"), "بيجهّز"),
    (("update", "tick", "step", "animate", "loop", "frame"), "بيحدّث كل فريم"),
    (("render", "draw", "paint", "show", "display"), "بيرسم"),
    (("create", "make", "build", "new", "spawn", "gen", "generate", "add", "push", "append", "insert"), "بيعمل"),
    (("load", "read", "parse", "decode", "import"), "بيقرا"),
    (("save", "store", "persist", "write", "export", "encode"), "بيحفظ"),
    (("get", "fetch", "find", "query", "search", "pick", "select", "lookup"), "بيجيب"),
    (("set", "apply", "assign", "bind"), "بيحدّد"),
    (("remove", "delete", "clear", "destroy", "dispose", "kill", "drop"), "بيشيل"),
    (("is", "has", "can", "should", "check", "validate", "test", "assert", "verify"), "بيتأكد"),
    (("handle", "on", "listen", "watch", "observe", "poll"), "بيتنفّذ لما يحصل"),
    (("move", "walk", "run", "jump", "swing", "slide", "fly", "rotate", "turn"), "بيحرّك"),
    (("cast", "fire", "shoot", "hit", "damage", "attack", "strike", "explode"), "بيضرب"),
    (("compute", "calc", "calculate", "lerp", "clamp", "dist", "angle", "normalize", "sum", "average"), "بيحسب"),
    (("resize", "fit", "layout", "scale"), "بيظبط المقاس"),
    (("send", "post", "emit", "publish", "notify"), "بيبعت"),
    (("start", "open", "begin", "launch", "enter"), "بيبدأ"),
    (("stop", "close", "end", "pause", "exit", "quit", "cancel"), "بيوقف"),
    (("reset", "restart", "restore", "undo"), "بيرجّع من الأول"),
    (("format", "print", "log", "toast", "alert"), "بيطلّع"),
    (("main", "run", "exec", "start", "boot"), "بيشغّل"),
    (("toggle", "switch", "enable", "disable"), "بيشغّل/بيقفل"),
    (("merge", "combine", "join", "concat"), "بيجمّع"),
    (("classify", "detect", "recognize", "predict"), "بيصنّف"),
    (("filter", "smooth", "smoothstep", "damp", "lerp"), "بينقّي/ينعّم"),
    (("mix", "blend", "interp"), "بيخلط"),
    (("put", "insert", "place", "attach"), "بيحط"),
    (("snapshot", "capture", "grab"), "بياخد لقطة"),
    (("awaken", "enable", "activate"), "بيشغّل"),
    (("wait", "sleep", "delay", "schedule"), "بيستنى"),
    (("spell", "ability"), "بيعمل الحركة"),
])

OBJECTS = OrderedDict([
    (("hand", "hands", "palm", "finger", "fingers", "gesture", "gestures", "lm", "landmark", "landmarks"), "الإيد"),
    (("cam", "camera", "video", "feed", "stream"), "الكاميرا"),
    (("world", "arena", "level", "map", "terrain", "ground", "scene", "biome", "zone", "zones"), "العالم"),
    (("enemy", "enemies", "mob", "mobs", "monster", "monsters", "boss", "ai"), "الأعداء"),
    (("spell", "spells", "cast", "magic", "ability", "abilities", "skill", "skills", "bolt", "beam"), "التعاويذ"),
    (("hud", "ui", "menu", "screen", "panel", "card", "cards", "label", "text", "toast", "overlay"), "الواجهة"),
    (("save", "saves", "storage", "progress", "state", "store"), "الحفظ"),
    (("sound", "sounds", "audio", "music", "sfx"), "الصوت"),
    (("shard", "shards", "coin", "coins", "score", "points", "xp", "gold"), "النقط"),
    (("map", "minimap", "radar"), "الخريطة"),
    (("player", "hero", "char", "character", "avatar"), "اللاعب"),
    (("wave", "waves", "round", "rounds", "level"), "الموجات"),
    (("pose", "poses", "reading", "calib", "calibration"), "وضع الإيد"),
    (("input", "key", "keys", "keyboard", "mouse", "pointer", "touch", "event", "events"), "المدخلات"),
    (("server", "http", "api", "route", "routes", "endpoint"), "السيرفر"),
    (("request", "requests", "req"), "الطلب"),
    (("response", "resp", "reply"), "الرد"),
    (("session", "sessions", "cookie", "cookies"), "الجلسة"),
    (("file", "files", "dir", "folder", "fs", "path", "paths"), "الملفات"),
    (("data", "json", "db", "database", "row", "rows", "table", "record"), "البيانات"),
    (("config", "settings", "options", "env", "const", "constants", "default", "defaults"), "الإعدادات"),
    (("fx", "effect", "effects", "particle", "particles", "smoke", "spark", "sparks", "ring", "rings", "glow", "post"), "المؤثرات"),
    (("tree", "trees", "rock", "rocks", "grass", "prop", "props", "decor"), "تفاصيل العالم"),
    (("sky", "clouds", "sun", "moon", "stars"), "السماء"),
    (("light", "lights", "shadow", "shadows"), "الإضاءة"),
    (("mat", "material", "materials", "texture", "textures", "shader", "shaders"), "الخامات"),
    (("wizard", "mage", "caster"), "الساحر"),
    (("rift", "portal", "gate"), "الشق"),
    (("region", "regions", "area", "areas", "biome"), "المناطق"),
    (("day", "night", "time"), "النهار والليل"),
    (("time", "dt", "delta", "clock", "timer", "fps"), "الوقت"),
    (("pos", "position", "vec", "vector", "quat", "matrix", "rot", "rotation", "angle"), "الأماكن والزوايا"),
    (("dist", "distance", "len", "length"), "المسافات"),
    (("enemy", "damage", "health", "hp", "hurt", "dead"), "الصحة والضرب"),
    (("spawn", "spawning", "summon"), "الطلوع"),
    (("net", "socket", "ws", "sync"), "الاتصال"),
    (("bot", "bots", "agent", "agents", "model", "llm", "prompt", "chat"), "الموديل"),
    (("user", "users", "account", "auth", "login", "token", "tokens"), "المستخدمين"),
    (("button", "btn", "click", "tap"), "الزرار"),
    (("color", "colors", "theme", "style", "css", "class", "classes"), "الألوان والشكل"),
])


def describe_name(name, kind="function"):
    words = split_name(name)
    if ("path" in words or "route" in words) and any(w in words for w in ("dist", "distance", "len", "length")):
        return "بيحسب المسافة"
    if any(w in words for w in ("len", "length", "size")) and not any(
            w in words for w in ("set", "get", "update", "resize")):
        return "بيحسب الطول"
    verb = None
    for keys, ar in VERBS.items():
        for w in words:
            if w in keys:
                verb = ar
                break
        if verb:
            break
    objs = []
    for w in words:
        for keys, ar in OBJECTS.items():
            if w in keys and ar not in objs:
                objs.append(ar)
                break
    obj = " و".join(objs[:2])
    if kind == "class":
        if obj:
            return "كلاس بيمسك %s" % obj
        return "كلاس جوه الملف"
    if verb and obj:
        return "%s %s" % (verb, obj)
    if verb:
        return verb
    if obj:
        return "بيشتغل على %s" % obj
    return "دالة مساعدة"


JS_ROLE_BY_NAME = [
    (r"world|terrain|arena|level|biome|zone", "بيبني عالم اللعبة: الأرض والتفاصيل اللي بتتحرك فيها"),
    (r"enem|mob|monster|boss", "بيتحكم في الأعداء: حركتهم، صحتهم، وضربهم"),
    (r"spell|cast|magic|abil|skill", "بيعرّف الحركات وإيه اللي بيحصل بالظبط لما تستخدمها"),
    (r"hud|ui|menu|screen|panel|overlay|toast", "بيظبط اللي بيتكتب على الشاشة: الأرقام والكروت والقوائم"),
    (r"hand|cam|gesture|track", "بيقرا حركة إيدك من الكاميرا ويحوّلها لأرقام الكود يفهمها"),
    (r"fx|particle|shader|post|vfx|effect", "بيعمل المؤثرات: شظايا، دخان، إضاءة"),
    (r"save|storage|persist", "بيحفظ تقدّمك ويرجّعه لما تفتح تاني"),
    (r"sim|scripted|mock|fake", "بيدّي إيد وهمية بدل الكاميرا، عشان تجرب من غير كاميرا"),
    (r"minimap", "بيرسم الخريطة الصغيرة اللي فوق"),
    (r"audio|sound|music", "بيشغّل الأصوات"),
    (r"util|helper|math|common|shared", "دوال صغيرة بيستخدمها باقي المشروع"),
    (r"config|const|settings", "ثوابت وإعدادات المشروع في مكان واحد"),
    (r"server|electron|shell|preload", "بيشغّل سيرفر محلي صغير ويفتح نافذة التطبيق"),
    (r"main|index|app|boot|game|engine", "بيوصّل الأجزاء ببعض ويشغّل كل حاجة من الأول"),
    (r"style|css", "بيظبط شكل الصفحة: الألوان والخطوط والمقاسات"),
]

PY_ROLE_BY_NAME = [
    (r"route|view|api|endpoint|handler|controller", "بيستقبل الطلبات من المتصفح ويرد عليها"),
    (r"model|schema|db|database|sql", "بيكلّم قاعدة البيانات ويوصّف شكل البيانات"),
    (r"scrap|crawl|spider", "بينزل على موقع ويجيب منه بيانات"),
    (r"bot|agent|chat|llm|prompt|ai", "بيشتغل على الموديل/البوت وبيكلّم الـ AI"),
    (r"cli|cmd|argparse|menu", "أداة بتتستخدم من الترمنال"),
    (r"util|helper|common|shared", "دوال صغيرة بيستخدمها باقي المشروع"),
    (r"config|const|settings", "إعدادات المشروع في مكان واحد"),
    (r"test|spec", "اختبارات بتتأكد إن الكود شغال صح"),
    (r"app|main|run|bot|server|manage", "بيشغّل البرنامج من الأول ويربط الأجزاء"),
    (r"train|dataset|data", "بيجهّز البيانات للتدريب أو التحليل"),
    (r"game|pygame", "لعبة أو رسم على الشاشة"),
]

CODE_CLUES = [
    (r"\bTHREE\.", "بيرسم بـ three.js"),
    (r"\bnew Scene\(", "بيعمل مشهد ثلاثي الأبعاد"),
    (r"\bfetch\s*\(", "بيكلم السيرفر"),
    (r"\baddEventListener\s*\(", "بيسمع لأحداث المتصفح (كليك، كيبورد، ريسايز)"),
    (r"\brequestAnimationFrame\s*\(", "بيتنادى كل فريم (٦٠ مرة في الثانية)"),
    (r"\blocalStorage\b", "بيخزّن حاجات في المتصفح"),
    (r"\bHandLandmarker\b|\bmediapipe\b|\bvision_bundle\b", "بيستخدم MediaPipe بتاع جوجل في قراية الإيد"),
    (r"\bgetContext\s*\(\s*['\"]2d", "بيرسم على canvas"),
    (r"\bgetContext\s*\(\s*['\"]webgl", "بيرسم بـ WebGL"),
    (r"\bJSON\.(parse|stringify)\b", "بيقرا ويكتب JSON"),
    (r"\bawait\b", "بيستنى حاجات بـ await"),
    (r"\bconsole\.", "بيطبع رسايل في الكونسول"),
    (r"\bsetInterval\s*\(", "بيكرّر حاجة كل فترة"),
    (r"\bprompt\s*\(|\bopenai\b|\banthropic\b", "بيكلّم موديل AI"),
    (r"\bsqlite3\b|\bSELECT\b", "بيكتب استعلامات قاعدة بيانات"),
    (r"\brequests\.|\bhttpx\.", "بيطلب من النت"),
    (r"\bsubprocess\b", "بيشغّل أوامر على الجهاز"),
    (r"\btkinter\b|\bPyQt\b|\bcustomtkinter\b", "بيعمل واجهة رسومية"),
]


def _clue_clauses(text, limit=3):
    out = []
    for pat, ar in CODE_CLUES:
        if re.search(pat, text):
            out.append(ar)
            if len(out) >= limit:
                break
    return out


def _role_from_name(rel, table):
    stem = os.path.splitext(os.path.basename(rel))[0].lower()
    for pat, ar in table:
        if re.search(pat, stem):
            return ar
    return None


def explain_file(proj, fi, py_mod=None, js_mod=None, call_index=None, problems_by_file=None):
    call_index = call_index or {}
    problems_by_file = problems_by_file or {}
    rep = {
        "rel": fi.rel,
        "lang": fi.lang,
        "lines": fi.lines,
        "code_lines": fi.code_lines,
        "purpose": "",
        "detail": [],
        "uses": [],
        "used_by": [],
        "parts": [],
        "notes": [],
        "problems": problems_by_file.get(fi.rel, []),
    }
    text = fi.text or ""

    if fi.lang == "html":
        return _explain_html(proj, fi, problems_by_file)

    if fi.lang == "css":
        rep["purpose"] = "بيظبط شكل الصفحة: الألوان والخطوط والمسافات."
        rep["detail"].append("مفيش فيه منطق — ده وصف للشكل بس. لو عايز تغيّر اللون أو الخط، هو هنا.")
        return rep
    if fi.lang == "bat":
        rep["purpose"] = "ملف أوامر ويندوز — ده اللي بتدوس عليه عشان تشغّل المشروع."
        rep["detail"].append("جواه أوامر بتتنفّذ بالترتيب في cmd. عادةً بيفتح بايثون أو npm ويشغّل الملف الرئيسي.")
        return rep
    if fi.lang == "json":
        if fi.rel.endswith("package.json"):
            rep["purpose"] = "بطاقة المشروع: اسمه، المكتبات اللي محتاجها، والأوامر اللي بتشغّله."
            pkg = proj.meta.get("package_json") or {}
            if pkg.get("scripts"):
                rep["detail"].append("أوامر جاهزة: " + "، ".join(sorted(pkg["scripts"].keys())))
            deps = list((pkg.get("dependencies") or {}).keys())
            if deps:
                rep["detail"].append("مكتبات برة المشروع: " + "، ".join(deps[:12]))
            if pkg.get("main"):
                rep["detail"].append("الملف اللي بيبدأ منه: %s" % pkg["main"])
            return rep
        rep["purpose"] = "بيانات ثابتة (مش كود): إعدادات أو محتوى بيقراه المشروع."
        keys = []
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                keys = list(obj.keys())[:8]
        except Exception:
            pass
        if keys:
            rep["detail"].append("فيه: " + "، ".join(keys))
        return rep
    if fi.lang == "env":
        rep["purpose"] = "ملف الأسرار: مفاتيح وباسوردات بتتقري من غير ما تتحط في الكود."
        rep["detail"].append("الملف ده المفروض ميترفعش على GitHub — لازم يكون مكتوب في .gitignore.")
        return rep

    # ---------- بايثون ----------
    if fi.lang == "py" and py_mod is not None:
        m = py_mod
        role = _role_from_name(fi.rel, PY_ROLE_BY_NAME)
        if m.error:
            rep["purpose"] = "الملف ده مش هيتقرا أصلاً — فيه خطأ في الصياغة."
        elif role:
            rep["purpose"] = role + "."
        elif m.functions or m.classes:
            bits = []
            if m.classes:
                bits.append("%s كلاس" % ar_num(len(m.classes)))
            if m.functions:
                bits.append("%s دالة" % ar_num(len(m.functions)))
            rep["purpose"] = "ملف بايثون فيه %s، بيشتغل على %s." % (
                " و".join(bits), _guess_topic_py(m) or "حاجة جوه المشروع")
        else:
            rep["purpose"] = "ملف صغير، غالبًا إعدادات أو كود بيتنفّذ بمجرد ما تفتحه."

        if m.doc:
            rep["detail"].append("المطوّر كتب عنه: \"%s\"" % short(m.doc, 160))
        if m.main_guard:
            rep["detail"].append("فيه سطر `if __name__ == \"__main__\"` — يعني لو شغّلت الملف ده لوحده، هينفّذ اللي تحت السطر ده.")
        if m.classes:
            for c in m.classes[:3]:
                rep["detail"].append("فيه كلاس %s%s — %s." % (
                    c.name,
                    (" بيرث من " + "، ".join(c.bases)) if c.bases else "",
                    describe_name(c.name, "class")))
        if m.imports:
            ext = sorted(set(i["module"].split(".")[0] for i in m.imports if i["module"] and not i["level"]))
            loc = sorted(set(i["module"] for i in m.imports if i["level"]))
            if ext:
                rep["uses"].extend(ext)
            if loc:
                rep["uses"].extend(["." * 1 + l for l in loc])
        parts = []
        for f in m.functions:
            d = describe_name(f.name)
            if d == "دالة مساعدة" and f.doc:
                d = "المطوّر كتب: \"%s\"" % short(f.doc.split("\n")[0], 70)
            parts.append({
                "name": f.name, "line": f.line, "kind": "دالة",
                "async": f.is_async,
                "desc": d,
                "called_by": sorted(set(call_index.get(f.name, set())) - {fi.rel}),
                "size": f.body_lines,
            })
        for c in m.classes:
            cd = describe_name(c.name, "class")
            if cd == "كلاس جوه الملف" and c.doc:
                cd = "المطوّر كتب: \"%s\"" % short(c.doc.split("\n")[0], 70)
            parts.append({
                "name": c.name, "line": c.line, "kind": "كلاس",
                "async": False,
                "desc": cd + (" — فيه " + ar_num(len(c.methods)) + " دالة" if c.methods else ""),
                "called_by": sorted(set(call_index.get(c.name, set())) - {fi.rel}),
                "size": c.body_lines,
            })
        if m.classes:
            biggest = max(m.classes, key=lambda c: len(c.methods))
            for meth in [x for x in biggest.methods if x.name != "__init__"][:6]:
                parts.append({
                    "name": meth.name, "line": meth.line,
                    "kind": "دالة جوه " + biggest.name, "async": meth.is_async,
                    "desc": describe_name(meth.name),
                    "called_by": sorted(set(call_index.get(meth.name, set())) - {fi.rel})[:2],
                    "size": meth.body_lines,
                })
        rep["parts"] = parts
        clues = _clue_clauses(text, 2)
        if clues:
            rep["detail"].append("من الكود: " + "، ".join(clues) + ".")
        return rep

    # ---------- جافاسكريبت ----------
    if fi.lang == "js" and js_mod is not None:
        m = js_mod
        role = _role_from_name(fi.rel, JS_ROLE_BY_NAME)
        if re.search(r"require\s*\(\s*['\"]electron|from\s+['\"]electron", text):
            role = "بيشغّل التطبيق كبرنامج ويندوز: بيفتح نافذة Electron وسيرفر محلي جوه اللعبة عشان تشتغل من غير إنترنت"
        if role:
            rep["purpose"] = role + "."
        elif m.funcs or m.classes:
            rep["purpose"] = "ملف جافاسكريبت فيه %s، جزء من المشروع." % " و".join(
                ([ar_num(len(m.classes)) + " كلاس"] if m.classes else []) +
                ([ar_num(len(m.funcs)) + " دالة"] if m.funcs else []))
        else:
            rep["purpose"] = "ملف جافاسكريبت صغير."
        clues = _clue_clauses(text, 3)
        if clues:
            rep["detail"].append("من الكود: " + "، ".join(clues) + ".")
        if m.classes:
            rep["detail"].append("فيه: " + "، ".join(
                "%s (%s)" % (c["name"], describe_name(c["name"], "class")) for c in m.classes[:4]))
            for c in m.classes[:2]:
                meths = m.class_methods(c["name"])
                if meths:
                    rep["detail"].append("دوال %s (%s): %s" % (
                        c["name"], ar_num(len(meths)),
                        "، ".join(x["name"] for x in meths[:8]) + ("…" if len(meths) > 8 else "")))
        local_imports = [i for i in m.imports if i["source"].startswith((".", "/"))]
        ext_imports = [i for i in m.imports if not i["source"].startswith((".", "/"))]
        for i in local_imports:
            t = resolve_js_path(proj, fi.rel, i["source"])
            if t:
                rep["uses"].append(t)
        for i in ext_imports:
            rep["uses"].append(i["source"])
        parts = []
        for f in m.funcs:
            if f["name"] in ("if", "for", "while", "switch", "catch", "function"):
                continue
            parts.append({
                "name": f["name"], "line": f["line"],
                "kind": "دالة" + (" async" if f["async"] else ""),
                "async": f["async"],
                "desc": describe_name(f["name"]),
                "called_by": sorted(set(call_index.get(f["name"], set())) - {fi.rel}),
                "size": 0,
            })
        for c in m.classes:
            parts.append({
                "name": c["name"], "line": c["line"], "kind": "كلاس", "async": False,
                "desc": describe_name(c["name"], "class"),
                "called_by": sorted(set(call_index.get(c["name"], set())) - {fi.rel}),
                "size": 0,
            })
        rep["parts"] = parts
        if m.classes:
            biggest = max(m.classes, key=lambda c: len(m.class_methods(c["name"])))
            meths = [x for x in m.class_methods(biggest["name"]) if x["name"] != "constructor"]
            for x in meths[:6]:
                rep["parts"].append({
                    "name": x["name"], "line": x["line"],
                    "kind": "دالة جوه " + biggest["name"], "async": x["async"],
                    "desc": describe_name(x["name"]),
                    "called_by": sorted(set(call_index.get(x["name"], set())) - {fi.rel})[:2],
                    "size": 0,
                })
        return rep

    rep["purpose"] = "ملف %s." % fi.lang
    return rep


def _explain_html(proj, fi, problems_by_file):
    text = fi.text
    rep = {"rel": fi.rel, "lang": "html", "lines": fi.lines, "code_lines": fi.code_lines,
           "purpose": "", "detail": [], "uses": [], "used_by": [], "parts": [], "notes": [],
           "problems": problems_by_file.get(fi.rel, [])}
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    _bad = ("http://", "https://", "//", "data:", "mailto:", "#")
    scripts = [m.group(1) for m in RE_HTML_SCRIPT.finditer(text)]
    scripts = [x for x in scripts if not x.startswith(_bad)]
    css = [m.group(1) for m in re.finditer(r"""<link\b[^>]*\bhref\s*=\s*["']([^"']+)["']""", text, re.I)]
    css = [x for x in css if not x.startswith(_bad)]
    ids = re.findall(r"""\bid\s*=\s*["']([\w\-:.]+)["']""", text)
    rep["purpose"] = "الصفحة نفسها: اللي بتفتح في المتصفح، وبتحمّل الكود اللي بيشغّل المشروع."
    if title:
        rep["detail"].append("اسمها في التاب: %s" % short(title.group(1).strip(), 60))
    if scripts:
        rep["detail"].append("بتحمّل الكود: " + "، ".join(scripts[:6]))
        rep["uses"].extend(scripts)
    if css:
        rep["detail"].append("بتحمّل التنسيق: " + "، ".join(css[:4]))
        rep["uses"].extend(css)
    if ids:
        rep["detail"].append("فيه %s عنصر بمعرّف (الكود بيوصلهم بالـ id): %s" % (
            ar_num(len(ids)), "، ".join(ids[:10])))
    if "dir=\"rtl\"" in text or "dir='rtl'" in text:
        rep["detail"].append("الصفحة متظبطة عربي من اليمين للشمال.")
    return rep


def _guess_topic_py(m):
    for keys, ar in OBJECTS.items():
        for w in split_name(os.path.basename(m.rel)):
            if w in keys:
                return ar
    names = " ".join([f.name for f in m.functions] + [c.name for c in m.classes])
    for keys, ar in OBJECTS.items():
        for w in split_name(names):
            if w in keys:
                return ar
    return None


# ----------------------------------------------------------------------------
# مصطلحات
# ----------------------------------------------------------------------------

GLOSSARY = OrderedDict([
    ("import", "بتجيب حاجة من ملف أو مكتبة تانية. من غيرها الأداة اللي بتستخدمها مش موجودة."),
    ("export", "بتخلي حاجة في الملف ده متاحة لباقي الملفات. لو مش معمولها export، محدش يقدر يستوردها."),
    ("class", "قالب بتعمل منه نسخ. الكلاس = الوصف، والنسخة (object) = الحاجة نفسها."),
    ("function", "قطعة كود ليها اسم، بتتنادى وقت ما تحتاجها، وبتاخد قيم وترجّع قيمة."),
    ("async", "دالة بتاخد وقت (زي ما تجيب حاجة من النت)، فبتسيب الكود يكمل وترجع لما تخلص."),
    ("await", "بتستنى نتيجة الدالة الـ async قبل ما تكمل. من غيرها بترجع لك Promise وهو لسه مش خلص."),
    ("Promise", "وعد بنتيجة هتيجي بعدين. لو مربوطة بـ await أو .then، مفيش مشكلة."),
    ("API", "باب بتكلم منه برنامج تاني — زي إنك تطلب من سيرفر يبعتلك بيانات."),
    ("DOM", "شجرة عناصر الصفحة اللي المتصفح بناها. getElementById بتدوّر جواها."),
    ("canvas", "مساحة في الصفحة الكود بيرسم عليها (شكل، لعبة، خريطة)."),
    ("state", "الحالة الحالية للبرنامج في لحظة معينة: فين اللاعب، كام نقطة، شغال ولا لأ."),
    ("frame", "البرنامج بيرسم صورة جديدة كل جزء من الثانية. ٦٠ فريم = ٦٠ صورة في الثانية."),
    ("module", "ملف كود مستقل، بيطلّع حاجات ويستورد حاجات."),
    ("JSON", "طريقة كتابة بيانات في شكل نص: { \"اسم\": \"قيمة\" }."),
    ("argument", "القيمة اللي بتبعتها للدالة وهي بتتنادى. لو بعت عدد غلط، الدالة هترفض تشتغل."),
    ("null", "قيمة معناها \"مفيش حاجة\". لو حاولت تقرا منها حاجة، البرنامج بيقف."),
    ("TypeError", "غلط بيحصل لما تحاول تستخدم حاجة من نوع مش متوقع (زي تقرا من null)."),
    ("ReferenceError", "غلط بيحصل لما تنادي اسم مش موجود أصلاً في الكود."),
    ("NameError", "نفس الفكرة في بايثون: اسم مش معرّف."),
    ("pip", "أداة بتنزّل مكتبات بايثون: pip install اسم_المكتبة."),
    ("npm", "أداة بتنزّل مكتبات جافاسكريبت: npm install اسم_المكتبة."),
])


def collect_terms(proj, reports):
    found = []
    text = " ".join(f.text for f in proj.code_files() if f.lang in ("py", "js"))
    checks = [
        ("import", r"\bimport\b"), ("export", r"\bexport\b"), ("class", r"\bclass\b"),
        ("function", r"\bfunction\b|\bdef\b"), ("async", r"\basync\b"), ("await", r"\bawait\b"),
        ("Promise", r"\bPromise\b|async\b"), ("API", r"(?i)\bapi\b"), ("DOM", r"document\."),
        ("canvas", r"getContext|canvas"), ("state", r"(?i)state"), ("frame", r"requestAnimationFrame|tick"),
        ("module", r"\bmodule\b|\bimport\b"), ("JSON", r"JSON\."),
        ("argument", r"\("), ("null", r"\bnull\b|\bNone\b"),
        ("TypeError", r"\.style|\.textContent|\.push\("),
        ("ReferenceError", r"\bis not defined\b|\bname\b"),
        ("NameError", r"\bimport\b"), ("pip", r"\bimport\b"),
        ("npm", r"require\(|package\.json"),
    ]
    for term, pat in checks:
        if re.search(pat, text):
            found.append(term)
    return found[:10]


# ----------------------------------------------------------------------------
# تقرير HTML
# ----------------------------------------------------------------------------

CSS = """
:root{
  --bg:#0d1117; --card:#151b23; --card2:#11161d; --line:#242c37;
  --txt:#e8eef5; --dim:#93a1b1; --acc:#ffb45c; --red:#ff6b6b;
  --orange:#ffa657; --blue:#79c0ff; --green:#7ee787;
}
*{box-sizing:border-box}
body{
  margin:0; background:var(--bg); color:var(--txt);
  font-family:'Noto Sans Arabic','Noto Kufi Arabic','Segoe UI',Tahoma,sans-serif;
  direction:rtl; text-align:right; line-height:1.95; font-size:16px;
  -webkit-font-smoothing:antialiased;
}
.wrap{max-width:1040px; margin:0 auto; padding:36px 26px 80px}
.hero{border-bottom:1px solid var(--line); padding-bottom:22px; margin-bottom:26px}
.kicker{color:var(--acc); font-size:13px; letter-spacing:.5px; margin-bottom:6px}
h1{font-size:40px; margin:0 0 6px; font-weight:800; letter-spacing:-.5px}
.path{color:var(--dim); font-size:13px; direction:ltr; text-align:right; word-break:break-all}
.stats{display:flex; gap:10px; flex-wrap:wrap; margin-top:18px}
.stat{background:var(--card); border:1px solid var(--line); border-radius:12px; padding:10px 16px; min-width:110px}
.stat b{display:block; font-size:22px; color:var(--acc); line-height:1.4}
.stat span{color:var(--dim); font-size:12px}
h2{font-size:22px; margin:34px 0 14px; padding-right:12px; border-right:4px solid var(--acc); line-height:1.5}
h3{font-size:17px; margin:18px 0 8px}
.card{background:var(--card); border:1px solid var(--line); border-radius:16px; padding:20px 22px; margin:14px 0}
.card p{margin:8px 0}
ol.start{padding-right:22px; margin:6px 0}
ol.start li{margin:9px 0}
.prob{background:var(--card2); border:1px solid var(--line); border-right:5px solid var(--dim);
  border-radius:12px; padding:14px 16px; margin:10px 0}
.prob.error{border-right-color:var(--red)}
.prob.warn{border-right-color:var(--orange)}
.prob.note{border-right-color:var(--blue)}
.prob-head{display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:4px}
.badge{font-size:12px; padding:2px 10px; border-radius:20px; background:#20262f; color:var(--dim)}
.prob.error .badge{background:rgba(255,107,107,.14); color:var(--red)}
.prob.warn .badge{background:rgba(255,166,87,.14); color:var(--orange)}
.prob.note .badge{background:rgba(121,192,255,.14); color:var(--blue)}
.loc{font-family:ui-monospace,Consolas,monospace; font-size:12.5px; color:var(--dim); direction:ltr}
.ptitle{font-weight:700; font-size:16.5px; margin:2px 0 6px}
.why,.fix{font-size:14.5px; color:var(--dim); margin:3px 0}
.why b,.fix b{color:var(--txt); font-weight:600}
pre{background:#0a0e13; border:1px solid var(--line); border-radius:12px; padding:16px;
  overflow-x:auto; direction:ltr; text-align:left; font-size:13.5px; line-height:1.75;
  font-family:ui-monospace,Consolas,'Courier New',monospace; color:#cdd9e5}
details{background:var(--card); border:1px solid var(--line); border-radius:14px; padding:0; margin:10px 0; overflow:hidden}
details[open]{background:var(--card)}
summary{cursor:pointer; padding:14px 18px; list-style:none; display:flex; gap:12px; align-items:baseline; flex-wrap:wrap}
summary::-webkit-details-marker{display:none}
summary::before{content:'▸'; color:var(--acc); font-size:13px}
details[open] summary::before{content:'▾'}
.fname{font-family:ui-monospace,Consolas,monospace; font-size:14px; color:var(--acc); direction:ltr}
.flines{color:var(--dim); font-size:12.5px}
.fsum{color:var(--txt); font-size:14.5px; flex:1; min-width:220px}
.fbody{padding:4px 18px 18px; border-top:1px solid var(--line)}
.tag{display:inline-block; font-size:12px; padding:1px 9px; border-radius:8px; background:#1d2530; color:var(--dim); margin:2px 3px 2px 0}
.tag.bad{background:rgba(255,107,107,.13); color:var(--red)}
.parts{width:100%; border-collapse:collapse; margin-top:8px; font-size:14.5px}
.parts td{padding:6px 8px; border-bottom:1px solid var(--line); vertical-align:top}
.parts td.n{font-family:ui-monospace,Consolas,monospace; color:var(--acc); direction:ltr; white-space:nowrap}
.parts td.l{color:var(--dim); font-size:12.5px; white-space:nowrap; direction:ltr}
.muted{color:var(--dim); font-size:13.5px}
ul.limits{padding-right:20px; color:var(--dim); font-size:14.5px}
ul.limits li{margin:7px 0}
.gl dt{color:var(--acc); font-family:ui-monospace,Consolas,monospace; font-size:13.5px; margin-top:10px}
.gl dd{margin:0 0 2px; color:var(--dim); font-size:14.5px}
.foot{margin-top:44px; padding-top:18px; border-top:1px solid var(--line); color:var(--dim); font-size:13px}
"""


def _sev_badge(sev):
    return {"error": "هيفشل", "warn": "غالبًا غلط", "note": "خد بالك"}.get(sev, sev)


def _prob_html(p):
    parts = ['<div class="prob %s">' % p["sev"],
             '<div class="prob-head"><span class="badge">%s</span>'
             '<span class="loc">%s:%s</span></div>' % (_sev_badge(p["sev"]), hesc(p["file"]), p["line"]),
             '<div class="ptitle">%s</div>' % hesc(p["title"])]
    if p.get("why"):
        parts.append('<div class="why"><b>ليه:</b> %s</div>' % hesc(p["why"]))
    if p.get("fix"):
        parts.append('<div class="fix"><b>اعمل إيه:</b> %s</div>' % hesc(p["fix"]))
    parts.append("</div>")
    return "".join(parts)


def render_html(proj, reports, mapdata, terms, started_at):
    n_code = len([f for f in proj.code_files() if f.lang in ("py", "js")])
    n_lines = sum(f.code_lines for f in proj.code_files() if f.lang in ("py", "js"))
    probs = proj.problems
    n_err = len([p for p in probs if p["sev"] == "error"])
    n_warn = len([p for p in probs if p["sev"] == "warn"])
    n_note = len([p for p in probs if p["sev"] == "note"])

    h = []
    h.append('<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">')
    h.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    h.append("<title>شارح — %s</title><style>%s</style></head><body><div class=\"wrap\">" % (hesc(proj.name), CSS))

    # ---------- هيدر
    h.append('<header class="hero">')
    h.append('<div class="kicker">شارح · تقرير المشروع</div>')
    h.append("<h1>%s</h1>" % hesc(proj.name))
    h.append('<div class="path">%s</div>' % hesc(proj.root))
    h.append('<div class="stats">')
    h.append('<div class="stat"><b>%s</b><span>ملف كود</span></div>' % ar_num(n_code))
    h.append('<div class="stat"><b>%s</b><span>سطر كود</span></div>' % ar_num(n_lines))
    h.append('<div class="stat"><b>%s</b><span>هتوقف التشغيل</span></div>' % ar_num(n_err))
    h.append('<div class="stat"><b>%s</b><span>غالبًا غلط</span></div>' % ar_num(n_warn))
    h.append('<div class="stat"><b>%s</b><span>خد بالك</span></div>' % ar_num(n_note))
    h.append("</div></header>")

    # ---------- ابدأ من هنا
    h.append('<h2>ابدأ من هنا</h2><div class="card"><ol class="start">')
    if mapdata["entries"]:
        e = mapdata["entries"][0]
        kids = [k for k in mapdata["edges"].get(e["rel"], [])][:4]
        line = "المشروع بيبدأ من <b>%s</b> (%s)" % (hesc(e["rel"]), hesc(e["label"]))
        if kids:
            line += "، وبعدها بينادي " + "، ".join("<b>%s</b>" % hesc(k) for k in kids)
        h.append("<li>%s.</li>" % line)
    else:
        h.append("<li>مش لاقي نقطة بداية واضحة (مفيش index.html ولا main). دي حاجة تستاهل تسأل نفسك عنها.</li>")
    if mapdata["top_logic"]:
        h.append("<li>أكبر الملفات اللي فيهم الشغل: %s.</li>" % (
            "، ".join("<b>%s</b> (%s سطر)" % (hesc(t["rel"]), ar_num(t["lines"])) for t in mapdata["top_logic"][:3])))
    if probs:
        h.append("<li>لقيت <b>%s</b> حاجة: %s هتوقف التشغيل، و%s غالبًا غلط، و%s خد بالك منها. التفاصيل تحت.</li>" % (
            ar_num(len(probs)), ar_num(n_err), ar_num(n_warn), ar_num(n_note)))
    else:
        h.append("<li>ملقتش أي غلط واضح في الكود اللي الأداة بتعرفه. (ده مش معناه إن المشروع سليم ١٠٠٪ — شوف قسم الحدود في الآخر.)</li>")
    h.append("<li>كل ملف مشروح تحت بالعربي — دوس على اسمه يتفتح.</li>")
    h.append("</ol></div>")

    # ---------- المشاكل
    h.append("<h2>الغلط اللي لقيته</h2>")
    if not probs:
        h.append('<div class="card"><p class="muted">مفيش. الكود نضيف من ناحية الحاجات اللي الأداة بتفحصها.</p></div>')
    else:
        for sev, label in (("error", "الحاجات اللي هتوقف التشغيل"),
                           ("warn", "حاجات غالبًا غلط"),
                           ("note", "حاجات خد بالك منها")):
            group = [p for p in probs if p["sev"] == sev]
            if not group:
                continue
            h.append("<h3>%s (%s)</h3>" % (label, ar_num(len(group))))
            for p in group:
                h.append(_prob_html(p))

    # ---------- الخريطة
    h.append("<h2>خريطة المشروع</h2>")
    tree = render_tree(proj, mapdata)
    h.append('<div class="card"><p class="muted">مين بيستدعي مين. الرقم اللي في القوس هو عدد سطور الكود.</p>')
    h.append("<pre>%s</pre>" % hesc(tree or "(مفيش)"))
    if mapdata["launchers"]:
        h.append('<p class="muted">ملفات التشغيل: %s</p>' % "، ".join(hesc(b) for b in mapdata["launchers"]))
    if mapdata["top_logic"]:
        h.append("<p><b>المنطق الأساسي:</b> " + "، ".join(
            "%s (%s)" % (hesc(t["rel"]), ar_num(t["lines"])) for t in mapdata["top_logic"]) + "</p>")
    h.append("</div>")

    # ---------- الملفات
    h.append("<h2>الملفات، واحد واحد</h2>")
    for rep in reports:
        npr = len(rep["problems"])
        h.append("<details%s>" % (" open" if rep["rel"] in [e["rel"] for e in mapdata["entries"][:1]] else ""))
        h.append("<summary><span class=\"fname\">%s</span><span class=\"flines\">%s سطر</span>"
                 "<span class=\"fsum\">%s</span>%s</summary>" % (
                     hesc(rep["rel"]), ar_num(rep["code_lines"]), hesc(rep["purpose"]),
                     ('<span class="tag bad">%s</span>' % ar_word(npr, "مشكلة واحدة", "مشكلتين", "مشاكل")) if npr else ""))
        h.append('<div class="fbody">')
        for d in rep["detail"][:7]:
            h.append('<p class="muted">%s</p>' % hesc(d))
        if rep["uses"]:
            h.append("<p><b>بياخد من:</b> %s</p>" % " ".join(
                '<span class="tag">%s</span>' % hesc(u) for u in rep["uses"][:14]))
        if rep["used_by"]:
            h.append("<p><b>بيستخدمه:</b> %s</p>" % " ".join(
                '<span class="tag">%s</span>' % hesc(u) for u in rep["used_by"][:14]))
        if rep["parts"]:
            h.append("<table class=\"parts\">")
            for pt in rep["parts"][:9]:
                callers = "، ".join(pt["called_by"][:3])
                extra = (" — بيتنادى من " + callers) if callers else ""
                h.append("<tr><td class=\"n\">%s</td><td class=\"l\">سطر %d</td>"
                         "<td><span class=\"muted\">(%s)</span> %s%s</td></tr>" % (
                             hesc(pt["name"]), pt["line"],
                             hesc(pt["kind"]), hesc(pt["desc"]), hesc(extra)))
            h.append("</table>")
            if len(rep["parts"]) > 9:
                h.append('<p class="muted">وفيه %s في الملف مش مكتوبة هنا.</p>' % ar_word(len(rep["parts"]) - 9, "حاجة واحدة تانية", "حاجتين تانيين", "حاجات تانية"))
        for p in rep["problems"]:
            h.append(_prob_html(p))
        h.append("</div></details>")

    # ---------- مصطلحات
    if terms:
        h.append("<h2>مصطلحات ظهرت في الكود</h2><div class=\"card\"><dl class=\"gl\">")
        for t in terms:
            if t in GLOSSARY:
                h.append("<dt>%s</dt><dd>%s</dd>" % (hesc(t), hesc(GLOSSARY[t])))
        h.append("</dl></div>")

    # ---------- الحدود
    h.append("<h2>الأداة دي متقدرش تشوف إيه</h2><div class=\"card\"><ul class=\"limits\">")
    for line in [
        "الغلط في المنطق: الكود ممكن يكون مكتوب صح وبيعمل حاجة غلط. الأداة بتقرا الشكل، مش بتفهم النية.",
        "الغلط اللي بيحصل وقت التشغيل: مصفوفة فاضية، رد سيرفر مختلف، كاميرا مش موصولة، إنترنت واقع.",
        "جوه المكتبات: three.js أو MediaPipe مش بيتحللوا، لو المشكلة جواهم مش هتظهر هنا.",
        "فحص الجافاسكريبت مبني على أنماط مش على مُترجِم كامل — أقوى حاجة فيه: الملفات الناقصة، الاستيراد الغلط، الأسماء غير المعرّفة، والـ async المنسي.",
        "شكل الصفحة والـ CSS: الأداة متعرفش إيه اللي بيطلع على الشاشة.",
        "مفيش أي حاجة بتتنفّذ — الأداة بتقرا الملفات بس، ومبتشغّلش كودك.",
    ]:
        h.append("<li>%s</li>" % hesc(line))
    h.append("</ul></div>")

    h.append('<div class="foot">شارح %s · %s · قرا %s ملف في المشروع</div>' % (
        VERSION, hesc(started_at), ar_num(len(proj.files))))
    h.append("</div></body></html>")
    return "".join(h)


# ----------------------------------------------------------------------------
# ملخص الترمنال
# ----------------------------------------------------------------------------

def print_console(proj, mapdata, report_path, limit=18):
    n_err = len([p for p in proj.problems if p["sev"] == "error"])
    n_warn = len([p for p in proj.problems if p["sev"] == "warn"])
    n_note = len([p for p in proj.problems if p["sev"] == "note"])
    out = []
    out.append("")
    out.append("شارح %s — %s" % (VERSION, proj.name))
    out.append("=" * 46)
    out.append("ملفات الكود: %s   |   المشاكل: %s هتوقف التشغيل، %s غالبًا غلط، %s خد بالك" % (
        ar_num(len([f for f in proj.code_files() if f.lang in ("py", "js")])), ar_num(n_err), ar_num(n_warn), ar_num(n_note)))
    out.append("")
    if proj.problems:
        out.append("الغلط اللي لقيته:")
        for p in proj.problems[:limit]:
            out.append("  [%s] %s:%s" % (_sev_badge(p["sev"]), p["file"], p["line"]))
            out.append("      %s" % p["title"])
        if len(proj.problems) > limit:
            out.append("  ... و%s حاجة كمان في التقرير" % ar_num(len(proj.problems) - limit))
        out.append("")
    else:
        out.append("ملقتش غلط واضح. (ده مش دليل إن الكود سليم — شوف حدود الأداة في التقرير.)")
        out.append("")
    out.append("خريطة المشروع:")
    tree = render_tree(proj, mapdata) or "(مفيش)"
    for line in tree.split("\n"):
        out.append("  " + line)
    out.append("")
    if mapdata["top_logic"]:
        out.append("أكبر الملفات: " + "، ".join("%s (%s)" % (t["rel"], ar_num(t["lines"])) for t in mapdata["top_logic"][:4]))
    out.append("")
    out.append("الشرح الكامل بالعربي: %s" % report_path)
    print("\n".join(out))


# ----------------------------------------------------------------------------
# شرح اختياري بموديل (لو حب يستخدم مفتاح) — الأداة شغالة من غيره
# ----------------------------------------------------------------------------

AI_SYSTEM = (
    "انت مهندس مصري شاطر، بتشرح كود لواحد بيبني برامج بنفسه لكن لسه مش متعلم لغة برمجة. "
    "بتكلمه بالمصري، جملة قصيرة وواضحة، من غير مبالغة ومن غير محاضرات. "
    "متشرحش سطر بسطر. قول الملف ده بيعمل ايه، وأهم ٤ حاجات جواه، وأي حاجة خطيرة شوفتها. "
    "لو مش متأكد من حاجة قول \"مش واضح\". رد بـ JSON بس بالشكل ده: "
    '{"purpose":"جملتين","details":["جملة","جملة"],"parts":[{"name":"اسم الدالة","desc":"بتعمل ايه"}]}'
)


def ai_explain(fi, rep, key, url, model):
    try:
        import urllib.request
    except Exception:
        return None
    code = fi.text
    if len(code) > 14000:
        code = code[:14000] + "\n// ... باقي الملف مقصوص"
    names = [p["name"] for p in rep.get("parts", [])][:14]
    user = "الملف: %s\n\nالدوال/الكلاسات اللي فيه: %s\n\nالكود:\n%s" % (
        fi.rel, ", ".join(names), code)
    payload = {
        "model": model,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": AI_SYSTEM},
            {"role": "user", "content": user},
        ],
    }
    req = urllib.request.Request(
        url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        text = data["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        obj = json.loads(m.group(0))
        return obj
    except Exception as e:
        sys.stderr.write("(الموديل مردّش: %s)\n" % str(e)[:120])
        return None


# ----------------------------------------------------------------------------
# التشغيل
# ----------------------------------------------------------------------------

ROOT_MARKERS = ("package.json", "index.html", ".git", "pyproject.toml", "setup.py",
                "requirements.txt", "main.py", "Cargo.toml", "go.mod")


def find_project_root(start):
    cur = os.path.abspath(start)
    first = cur
    for _ in range(4):
        for mk in ROOT_MARKERS:
            if os.path.exists(os.path.join(cur, mk)):
                return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return first


def prepare_target(target):
    if re.match(r"^(https?://|git@)", target or ""):
        tmp = os.path.join(tempfile.gettempdir(), "shareh-repo")
        if os.path.isdir(tmp):
            shutil.rmtree(tmp, ignore_errors=True)
        print("بننزّل الريبو…")
        try:
            subprocess.check_call(["git", "clone", "--depth", "1", target, tmp])
        except Exception as e:
            raise SystemExit("مش عارف أنزّل الريبو (محتاج git متسطّب): %s" % e)
        return tmp
    return target


def run(target, out=None, open_it=True, only=None, use_ai=False, ai_key=None,
        ai_url="https://api.openai.com/v1", ai_model="gpt-4o-mini", limit=18):
    import datetime
    started = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    root = prepare_target(target)
    only_file = None
    if os.path.isfile(root):
        only_file = os.path.basename(root)
        root = find_project_root(os.path.dirname(os.path.abspath(root)))
    proj = scan(root)

    # package.json
    pj = os.path.join(proj.root, "package.json")
    if os.path.isfile(pj):
        try:
            proj.meta["package_json"] = json.loads(read_text(pj) or "{}")
        except Exception:
            proj.meta["package_json"] = {}

    html_files = [f for f in proj.files if f.lang == "html"]
    specs = set()
    for f in html_files:
        if "importmap" in f.text:
            for mm in re.finditer(r'"([^"]+)"\s*:\s*"([^"]+)"', f.text):
                specs.add(mm.group(1))
    proj.meta["importmap_specs"] = specs
    py_mods = [PyModule(f) for f in proj.files if f.lang == "py"]
    js_mods = [JsModule(f) for f in proj.files if f.lang == "js" and not f.third_party]
    html_ids = all_ids_seen(proj)

    call_index = defaultdict(set)
    for m in js_mods:
        for c in m.calls:
            call_index[c["name"]].add(m.rel)
    for m in py_mods:
        for c in m.calls:
            call_index[c["name"]].add(m.rel)

    find_secrets(proj)
    analyze_python(proj, py_mods)
    analyze_js(proj, js_mods, html_ids, html_files)
    analyze_html(proj, html_files, html_ids)
    analyze_json(proj)
    if proj.meta.get("env_file") and not proj.meta["env_file"]["ignored"]:
        proj.add_problem(
            "warn", ".env", 0,
            "فيه ملف .env ومش مكتوب في .gitignore",
            "أول ما تعمل git add . هيتشحن مع المشروع، وكل الأسرار اللي جواه تبقى مكشوفة.",
            "افتح .gitignore وحط سطر: .env",
            "env")

    # شيل التكرار ورتّب
    seen = set()
    uniq = []
    for p in proj.problems:
        k = (p["file"], p["line"], p["title"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(p)
    uniq.sort(key=lambda p: (SEV_ORDER.get(p["sev"], 9), p["file"], p["line"]))
    proj.problems = uniq

    if only_file:
        proj.problems = [p for p in proj.problems if p["file"] == only_file or p["file"].endswith("/" + only_file)]
    mapdata = build_map(proj, py_mods, js_mods, html_files)
    problems_by_file = defaultdict(list)
    for p in proj.problems:
        problems_by_file[p["file"]].append(p)

    py_by_rel = dict((m.rel, m) for m in py_mods)
    js_by_rel = dict((m.rel, m) for m in js_mods)

    reports = []
    for fi in proj.code_files():
        if fi.lang not in ("py", "js", "html", "css", "json", "bat", "env"):
            continue
        if only_file and fi.rel != only_file and not fi.rel.endswith(only_file):
            continue
        rep = explain_file(proj, fi, py_by_rel.get(fi.rel), js_by_rel.get(fi.rel),
                           call_index, problems_by_file)
        rep["used_by"] = [r for r in mapdata["incoming"].get(fi.rel, [])]
        if use_ai and ai_key and fi.lang in ("py", "js"):
            got = ai_explain(fi, rep, ai_key, ai_url, ai_model)
            if got:
                if got.get("purpose"):
                    rep["purpose"] = str(got["purpose"])[:400]
                for d in (got.get("details") or [])[:5]:
                    rep["detail"].append("🤖 " + str(d)[:300])
                byname = dict((str(p.get("name", "")), str(p.get("desc", ""))) for p in (got.get("parts") or []))
                for pt in rep["parts"]:
                    if pt["name"] in byname and byname[pt["name"]]:
                        pt["desc"] = byname[pt["name"]][:160]
                rep["ai"] = True
        reports.append(rep)

    # ترتيب الملفات: نقاط البداية الأول
    entry_order = dict((e["rel"], i) for i, e in enumerate(mapdata["entries"]))
    lang_order = {"html": 0, "py": 1, "js": 2, "bat": 3, "css": 4, "json": 5, "env": 6}
    reports.sort(key=lambda r: (entry_order.get(r["rel"], 99), lang_order.get(r["lang"], 9), -r["code_lines"]))

    terms = collect_terms(proj, reports)
    html = render_html(proj, reports, mapdata, terms, started)

    if not out:
        out = os.path.join(proj.root, "shareh-report.html")
    out = os.path.abspath(out)
    with io.open(out, "w", encoding="utf-8") as f:
        f.write(html)

    print_console(proj, mapdata, out, limit=limit)
    if open_it:
        try:
            import webbrowser
            webbrowser.open("file://" + out.replace(os.sep, "/"))
        except Exception:
            pass
    return proj, out


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(
        prog="shareh",
        description="بيقرا مشروعك ويشرحه لك بالمصري، ويقولك الغلط قبل ما تشغّل.",
    )
    ap.add_argument("target", nargs="?", default=".", help="فولدر المشروع (أو لينك ريبو)")
    ap.add_argument("--out", default=None, help="مكان تقرير الـ HTML")
    ap.add_argument("--no-open", action="store_true", help="متفتحش التقرير في المتصفح")
    ap.add_argument("--only", default=None, help="ملف واحد بس تشرحه")
    ap.add_argument("--limit", type=int, default=18, help="كام مشكلة تظهر في الترمنال")
    ap.add_argument("--ai", action="store_true", help="شرح أغنى بموديل (بيحتاج مفتاح، وبيرفع الكود للـ API)")
    ap.add_argument("--ai-key", default=os.environ.get("SHAREH_API_KEY") or os.environ.get("OPENAI_API_KEY"))
    ap.add_argument("--ai-url", default=os.environ.get("SHAREH_API_URL", "https://api.openai.com/v1"))
    ap.add_argument("--ai-model", default=os.environ.get("SHAREH_MODEL", "gpt-4o-mini"))
    ap.add_argument("--version", action="version", version="shareh " + VERSION)
    args = ap.parse_args(argv)

    if args.ai and not args.ai_key:
        print("--ai محتاج مفتاح:  set SHAREH_API_KEY=sk-...   (هنكمل من غير موديل دلوقتي)")
        args.ai = False
    if args.ai:
        print("! --ai بيبعت كود الملفات لـ %s — متستخدمهاش على كود فيه أسرار." % args.ai_url)

    try:
        run(args.target, out=args.out, open_it=not args.no_open, only=args.only,
            use_ai=args.ai, ai_key=args.ai_key, ai_url=args.ai_url, ai_model=args.ai_model,
            limit=args.limit)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        raise
    except Exception:
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
