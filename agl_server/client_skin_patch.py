"""修正已核对构建的皮肤 DLC 预览字段；显式工具入口才修改本机资源。"""

import argparse
import hashlib
import json
import os
from pathlib import Path


ORIGINAL_SHA256 = '6f0c4cea44b0549db45cb01c8667e4feb7135160dc9aa9fe676e820552745941'
PATCHED_SHA256 = '66e1b201d8628947c62e0afe4aae66ee6d0d2e6d5045e9407588ddbf69df6a1e'


def patch_skin_bytecode(data: bytes) -> bytes:
    """仅修正匹配脚本的字符串常量和所属原型长度，重复应用保持字节不变。"""
    digest = hashlib.sha256(data).hexdigest()
    if digest == PATCHED_SHA256:
        return data
    if digest != ORIGINAL_SHA256:
        raise ValueError('NewHeroSkinView 构建不匹配，拒绝修改')
    patched = bytearray(data.replace(b'\x11dlcItemID_ss', b'\x0fdlcItemID_', 1))
    # 此哈希对应的按钮回调原型位于 28264，长度由 294 缩短为 292；指令保持不变。
    patched[28264:28266] = b'\xa4\x02'
    result = bytes(patched)
    if hashlib.sha256(result).hexdigest() != PATCHED_SHA256:
        raise ValueError('NewHeroSkinView 补丁自检失败')
    return result


def prepare_skin_bundle(raw: bytes) -> tuple[bytes, dict]:
    """复用已有 UnityPy 工具，只替换 scripts64 内唯一的皮肤界面 TextAsset。"""
    import UnityPy

    prefix = raw.find(b'UnityFS\0')
    if prefix < 0:
        raise ValueError('scripts64 缺少 UnityFS 标记')
    env = UnityPy.load(raw[prefix:])
    targets = [obj for obj in env.objects if obj.type.name == 'TextAsset'
               and obj.read().m_Name.lower() == 'newheroskinview.lua']
    if len(targets) != 1:
        raise ValueError(f'NewHeroSkinView 数量错误：{len(targets)}')
    asset = targets[0].read()
    original = asset.m_Script.encode('utf-8', errors='surrogateescape')
    patched = patch_skin_bytecode(original)
    detail = {'script_sha256': hashlib.sha256(patched).hexdigest(),
              'already_patched': original == patched, 'path_id': targets[0].path_id}
    if original == patched:
        return raw, detail
    asset.m_Script = patched.decode('utf-8', errors='surrogateescape')
    asset.save()
    targets[0].assets_file.mark_changed()
    return raw[:prefix] + next(iter(env.files.values())).save(packer='original'), detail


def apply_skin_patch(assets: Path, backup: Path) -> dict:
    """先保存当前包与清单，再登记新内容散列并原子切换清单，保留原包。"""
    manifest_path = assets / 'AssetHash_Info.bytes'
    manifest_raw = manifest_path.read_bytes()
    manifest = json.loads(manifest_raw)
    rows = [row for row in manifest['assetHashList'] if row.startswith('scripts64|')]
    if len(rows) != 1:
        raise ValueError('客户端 scripts64 清单项不唯一')
    _, digest, size = rows[0].split('|')
    if len(digest) != 32 or any(char not in '0123456789abcdef' for char in digest):
        raise ValueError('scripts64 散列无效')
    bundle_path = assets / digest[0] / digest[1] / (digest + '.ys')
    if not bundle_path.is_file():
        bundle_path = assets / (digest + '.ys')
    raw = bundle_path.read_bytes()
    if len(raw) != int(size) or hashlib.md5(raw).hexdigest() != digest:
        raise ValueError('scripts64 与清单不一致，拒绝修改')
    patched, detail = prepare_skin_bundle(raw)
    if detail['already_patched']:
        return {'bundle': str(bundle_path), **detail}
    backup.mkdir(parents=True, exist_ok=True)
    for name, data in ((digest + '.ys', raw), ('AssetHash_Info.' + hashlib.md5(manifest_raw).hexdigest() + '.bytes', manifest_raw)):
        destination = backup / name
        if destination.exists():
            if destination.read_bytes() != data:
                raise ValueError(f'已有备份内容不符：{destination}')
        else:
            with destination.open('xb') as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
    new_digest = hashlib.md5(patched).hexdigest()
    new_path = assets / new_digest[0] / new_digest[1] / (new_digest + '.ys')
    new_path.parent.mkdir(parents=True, exist_ok=True)
    with new_path.open('wb') as output:
        output.write(patched)
        output.flush()
        os.fsync(output.fileno())
    manifest['assetHashList'] = [f'scripts64|{new_digest}|{len(patched)}' if row == rows[0] else row
                               for row in manifest['assetHashList']]
    if manifest_path.read_bytes() != manifest_raw:
        raise ValueError('清单在生成补丁期间发生变化，已保留原清单')
    # 清单在同一目录原子替换；其他产物和备份由调用方指定到仓库外。
    temporary = assets / 'AssetHash_Info.skin-patch.tmp'
    created = False
    try:
        with temporary.open('xb') as output:
            created = True
            output.write(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, manifest_path)
    finally:
        if created:
            temporary.unlink(missing_ok=True)
    return {'old_bundle': str(bundle_path), 'new_bundle': str(new_path), 'backup': str(backup), **detail}


def main() -> None:
    """要求显式资源目录和备份目录，导入模块时不读取游戏或服务端配置。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets-dir', required=True, type=Path)
    parser.add_argument('--backup-root', required=True, type=Path)
    options = parser.parse_args()
    if not options.assets_dir.is_absolute() or not options.backup_root.is_absolute():
        parser.error('资源与备份目录须为绝对路径')
    print(json.dumps(apply_skin_patch(options.assets_dir.resolve(strict=True), options.backup_root.resolve()), ensure_ascii=False))


if __name__ == '__main__':
    main()
