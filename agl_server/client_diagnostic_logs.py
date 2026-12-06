"""从固定运行目录收集客户端采集快照，不跟随日志内的路径或文件系统链接。"""

import json
import os
from pathlib import Path
import re
import stat

_run_name = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}(?:[-.]\d+)?')
_session_name = re.compile(r'([0-9a-f]{32})\.jsonl')
_suffixes = ('.summary.json', '.unity.log', '.stdout.log', '.stderr.log')


def regular_info(path):
    """只接受普通文件，排除 Windows reparse point 和符号链接。"""
    info = path.lstat()
    if stat.S_ISREG(info.st_mode) and not path.is_symlink() and not getattr(info, 'st_file_attributes', 0) & 0x400:
        return info
    return None


def safe_directory(directory):
    """逐级检查受控目录，拒绝通过 junction 或符号链接跳出日志根目录。"""
    for path in (directory, *directory.parents):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or path.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            return False
    return True


def read_snapshot(path, original, limit):
    """在读取额度内保存末段和编码标记，核对文件身份；并发增长只读取本次大小。"""
    with path.open('rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(original, info):
            raise OSError('文件身份已改变')
        size = info.st_size
        truncated = size > limit
        if not truncated:
            raw = handle.read(size)
            return raw, raw, len(raw), False
        head = handle.read(min(2, limit // 2))
        offset = size - (limit - len(head))
        if head[:2] in (b'\xff\xfe', b'\xfe\xff') and offset % 2:
            offset += 1
        handle.seek(offset)
        raw = handle.read(size - offset)
        return head, raw, len(head) + len(raw), True


def read_prefix(path, original, limit):
    """先以有限首段判断会话时间，避免较新的大日志耗尽旧时段的读取额度。"""
    with path.open('rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(original, info):
            raise OSError('文件身份已改变')
        return handle.read(min(info.st_size, 16384, limit))


def filetime(value):
    """识别控制端 FILETIME 时间戳，排除布尔值和越界数字。"""
    if type(value) is int and 116444736000000000 <= value <= 2650467743999999999:
        return (value - 116444736000000000) / 10000000
    return None


def event_rows(raw, identity):
    """逐行解析属于当前会话的记录，返回原行文字及控制端观察时间。"""
    rows, invalid = [], False
    for raw_line in raw.removeprefix(b'\xef\xbb\xbf').split(b'\n'):
        if not raw_line.strip():
            continue
        try:
            line = raw_line.decode('utf-8')
            row = json.loads(line)
            stamp = filetime(row.get('observed_filetime')) if isinstance(row, dict) else None
            if stamp is None or row.get('session_id') != identity:
                raise ValueError('无效会话记录')
            rows.append((stamp, line))
        except ValueError:
            invalid = True
    return rows, invalid


def collect_client_logs(directory, start, end, warnings, budget, file_limit, file_count):
    """兼容同名运行目录及旧 client 目录，按会话窗口收集五类文件并限制大小。"""
    files, candidates = [], []
    try:
        if not safe_directory(directory):
            warnings.append('hook-logs：日志目录包含链接，已跳过')
            return files
        runs = sorted((path for path in directory.iterdir() if path.name == 'client' or _run_name.fullmatch(path.name)),
                      key=lambda path: path.name, reverse=True)
        if len(runs) > file_count:
            warnings.append(f'hook-logs：仅检查最近 {file_count} 个运行目录')
        for run in runs[:file_count]:
            if not safe_directory(run):
                warnings.append(f'hook-logs/{run.name}：目录包含链接，已跳过')
                continue
            for path in run.iterdir():
                if _session_name.fullmatch(path.name):
                    info = regular_info(path)
                    if info is not None:
                        candidates.append((info.st_mtime, str(path), path, info))
    except OSError:
        warnings.append('hook-logs：有日志目录不存在或无法读取')
    candidates.sort(reverse=True)
    if len(candidates) > file_count:
        warnings.append(f'hook-logs：仅检查最近 {file_count} 个会话')
    for _, _, path, original in candidates[:file_count]:
        if budget < 128 or len(files) >= file_count:
            warnings.append('hook-logs：已达到读取或文件数量上限，剩余会话未收集')
            break
        identity = path.stem
        name = f'hook-logs/{path.parent.name}/{path.name}'
        try:
            if not safe_directory(path.parent):
                raise OSError('目录身份已改变')
            prefix = read_prefix(path, original, min(file_limit, budget))
            budget -= len(prefix)
        except OSError:
            warnings.append(f'{name}：无法读取，已跳过')
            continue
        first, _ = event_rows(prefix[:prefix.rfind(b'\n') + 1], identity)
        stamps = [stamp for stamp, _ in first]
        if not stamps:
            warnings.append(f'{name}：没有可识别的会话时间，已跳过')
            continue
        related = []
        for suffix in _suffixes:
            related_path = path.with_name(identity + suffix)
            try:
                info = regular_info(related_path)
                if info is None:
                    warnings.append(f'hook-logs/{path.parent.name}/{related_path.name}：文件包含链接或不是普通文件，已跳过')
                else:
                    related.append((suffix, related_path, info))
            except FileNotFoundError:
                if suffix == '.summary.json':
                    warnings.append(f'{name}：会话摘要尚未生成或缺失')
            except OSError:
                warnings.append(f'{name}：有关联日志无法读取')
        # 原始文件可在控制端停止后继续增长，因此窗口延伸至关联文件的最后修改时间。
        session_start = min(stamps)
        session_end = max(max(stamps), original.st_mtime, *(info.st_mtime for _, _, info in related))
        if session_start > end or session_end < start:
            continue
        if budget <= 0:
            warnings.append('hook-logs：已达到读取上限，剩余会话未收集')
            break
        try:
            head, raw, consumed, truncated = read_snapshot(path, original, min(file_limit - len(prefix), budget))
            budget -= consumed
        except OSError:
            warnings.append(f'{name}：无法读取，已跳过')
            continue
        if truncated:
            raw = raw.partition(b'\n')[2]
        rows, invalid = event_rows(raw, identity)
        if truncated:
            warnings.append(f'{name}：仅保留读取额度内的末尾记录，较早事件可能缺失')
        if invalid:
            warnings.append(f'{name}：不完整或无效的记录已跳过')
        text = ''.join(line + '\n' for stamp, line in rows if start <= stamp <= end)
        files.append({'name': name, 'selection': 'observed_filetime', 'content': text})
        for suffix, related_path, info in related:
            name = f'hook-logs/{path.parent.name}/{related_path.name}'
            if len(files) >= file_count or budget <= 0:
                warnings.append('hook-logs：已达到读取或文件数量上限，剩余日志未收集')
                break
            limit = min(file_limit, budget)
            if suffix == '.summary.json' and info.st_size > limit:
                warnings.append(f'{name}：摘要超过读取上限，已跳过，避免导出残缺 JSON')
                continue
            try:
                if not safe_directory(path.parent):
                    raise OSError('目录身份已改变')
                head, raw, consumed, truncated = read_snapshot(related_path, info, limit)
                budget -= consumed
                if suffix == '.summary.json':
                    report = json.loads(raw)
                    if not isinstance(report, dict) or report.get('session_id') != identity:
                        raise ValueError('会话身份无效')
                if truncated and head[:2] in (b'\xff\xfe', b'\xfe\xff'):
                    raw = head[:2] + raw
                text = raw.decode('utf-16' if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig', errors='replace')
            except (OSError, ValueError):
                warnings.append(f'{name}：无法读取完整有效的文件快照，已跳过')
                continue
            if truncated:
                text = text.partition('\n')[2]
                warnings.append(f'{name}：仅读取文件末尾，较早日志可能缺失')
            if '\ufffd' in text:
                warnings.append(f'{name}：无法解码的字符已替换')
            files.append({'name': name, 'selection': 'session_snapshot' if suffix == '.summary.json' else 'session_window', 'content': text})
    if files:
        warnings.append('hook-logs：JSONL 按控制端观察时间筛选；摘要及无逐行时间的原始日志按会话窗口纳入快照，可能包含所选时段以外内容；空文件也保留')
    else:
        warnings.append('hook-logs：未收集到所选时间范围的客户端日志')
    return files
