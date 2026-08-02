"""Notifier — 信号格式化和邮件通知。

format_signals: 纯逻辑，把 Signal 列表格式化为可读文本。
send_notification: 通过 SMTP 发送邮件通知。
"""
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.signal_generator import Signal

# ── SMTP 配置 ──
CONFIG_PATH = Path(__file__).parent.parent / "data" / "config.json"

# QQ 邮箱 SMTP 默认配置
SMTP_HOST = "smtp.qq.com"
SMTP_PORT = 587


def _load_config() -> dict:
    """加载邮件配置。"""
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _get_smtp_credentials() -> tuple[str, str, str, str]:
    """获取 SMTP 凭据，优先环境变量，其次 config.json，返回 (host, port, sender, password)。"""
    import os

    # 优先从环境变量读取（兼容 ~/.zshrc 中的 MONITOR_* 变量）
    host = os.environ.get("MONITOR_SMTP_HOST") or ""
    port_str = os.environ.get("MONITOR_SMTP_PORT") or ""
    sender = os.environ.get("MONITOR_EMAIL_USER") or ""
    password = os.environ.get("MONITOR_EMAIL_PASS") or ""

    if host and port_str and sender and password:
        return host, int(port_str), sender, password

    # 回退到 config.json
    config = _load_config()
    host = config.get("smtp_host", SMTP_HOST)
    port = config.get("smtp_port", SMTP_PORT)
    sender = config.get("email", "")
    password = config.get("smtp_password", "")
    return host, port, sender, password


def _send_email_smtp(subject: str, body: str) -> bool:
    """通过 SMTP 发送邮件，返回是否成功。"""
    host, port, sender, password = _get_smtp_credentials()

    if not sender:
        print("⚠️  未配置邮箱地址，请编辑 data/config.json 中的 email 字段")
        return False

    if not password:
        print("⚠️  未配置 SMTP 授权码，请编辑 data/config.json 中的 smtp_password 字段")
        print("  QQ邮箱获取方式: 设置 → 账户 → POP3/SMTP服务 → 生成授权码")
        return False

    msg = MIMEMultipart()
    msg["From"] = sender
    msg["To"] = sender  # 发给自己
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    try:
        server = smtplib.SMTP(host, port, timeout=15)
        server.starttls()
        server.login(sender, password)
        server.sendmail(sender, [sender], msg.as_string())
        server.quit()
        return True
    except smtplib.SMTPAuthenticationError:
        print("⚠️  SMTP 认证失败，请检查邮箱地址和授权码是否正确")
        return False
    except Exception as e:
        print(f"⚠️  邮件发送失败: {e}")
        return False


def format_signals(signals: list[Signal]) -> str:
    """把信号列表格式化为可读的邮件正文。"""
    if not signals:
        return "今日暂无信号，标的池无变动。"

    lines = ["红利股信号报告", "=" * 40, ""]

    entry_signals = [s for s in signals if s.type == "entry"]
    exit_signals = [s for s in signals if s.type == "exit"]

    if entry_signals:
        lines.append(f"【入场信号】({len(entry_signals)} 只)")
        lines.append("-" * 40)
        for s in entry_signals:
            lines.append(f"  {s.name}({s.code})")
            lines.append(f"    股息率: {s.dividend_yield:.2%}")
            lines.append(f"    现价: {s.price:.2f}")
            lines.append(f"    原因: {s.reason}")
            lines.append("")

    if exit_signals:
        lines.append(f"【出场信号】({len(exit_signals)} 只)")
        lines.append("-" * 40)
        for s in exit_signals:
            lines.append(f"  {s.name}({s.code})")
            lines.append(f"    股息率: {s.dividend_yield:.2%}")
            lines.append(f"    现价: {s.price:.2f}")
            lines.append(f"    原因: {s.reason}")
            lines.append("")

    lines.append("=" * 40)
    lines.append(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("本信号由红利股投资助手自动生成，仅供参考，不构成投资建议。")
    return "\n".join(lines)


def send_notification(signals: list[Signal]) -> bool:
    """格式化信号并发送邮件通知。无信号时不发送，返回是否发送成功。"""
    if not signals:
        print("  今日无信号，跳过邮件发送。")
        return True

    body = format_signals(signals)
    subject = f"红利股信号：{len(signals)} 条提醒"
    return _send_email_smtp(subject=subject, body=body)
