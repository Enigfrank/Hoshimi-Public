"""扭曲梦境的难度、池内首领、重置代次和积分领奖事实。"""

from copy import deepcopy
from functools import lru_cache

from .activity_periods import period_window
from .gameplay_protocol import read_client_data


def advance_state(user: dict) -> dict:
    """以固定梦境周期隔离积分与领奖，查询不延长周期。"""
    start, _ = period_window('dream')
    state = user.setdefault('boss_advance_state', {'period': start, 'modes': {},
                                                 'legacy_claims': list(user.get('boss_receive_points') or [])})
    if state['period'] != start:
        state.clear()
        state.update({'period': start, 'modes': {}})
    return state


def advance_mode(user: dict, advance_id: int) -> dict:
    """每个难度独立保存首领记录和已领取阈值，不借用复用的关卡 ID。"""
    return advance_state(user)['modes'].setdefault(str(advance_id), {'bosses': {}, 'claimed': []})


def boss_record(user: dict, advance_id: int, boss_id: int) -> dict:
    """新首领记录带完整通关字段；重置后仍保留递增的代次。"""
    return advance_mode(user, advance_id)['bosses'].setdefault(str(boss_id), {
        'generation': 0, 'clear_times': 0, 'stars': [], 'max_point': 0,
        'last_heroes': [], 'used_heroes': []})


def total_point(user: dict, advance_id: int) -> int:
    """仅合计当前难度启用的首领积分。"""
    from .challenge_data import boss_advance_pool, challenge_catalog
    advance = next(row for row in challenge_catalog()['advance'] if row['id'] == advance_id)
    return sum(boss_record(user, advance_id, row['id'])['max_point']
               for row in boss_advance_pool(user, advance))


def open_difficulties(user: dict) -> list[int]:
    """常规与扭曲Ⅰ按等级开放；扭曲Ⅱ按扭曲Ⅰ积分开放。"""
    from .challenge_data import challenge_catalog
    rows = challenge_catalog()['advance']
    if user.get('account_template') != 'normal' or user.get('official_unlock'):
        return [row['id'] for row in rows]
    return [row['id'] for row in rows if (
        total_point(user, 101) >= row['open_condition'] if row['id'] == 102
        else user.get('level', 1) >= row['open_condition'])]


def select_difficulty(user: dict, selected: int) -> None:
    """45202 接受配置 ID；45201.mode 仅表示普通或扭曲。"""
    from .challenge_data import challenge_catalog
    row = next((row for row in challenge_catalog()['advance'] if row['id'] == selected), None)
    if row is None or selected not in open_difficulties(user):
        raise ValueError('梦境难度未开放')
    user['boss_mode'] = row['type']
    if row['type'] == 2:
        user['boss_advance_id'] = selected
    else:
        user['boss_area_id'] = selected


def current_boss(user: dict, boss_id: int) -> tuple[dict, dict]:
    """拒绝把其他难度或池外首领用于编队、词缀和战斗。"""
    from .challenge_data import boss_advance, boss_advance_pool
    advance = boss_advance(user)
    pool = next((row for row in boss_advance_pool(user, advance) if row['id'] == boss_id), None)
    if pool is None or advance['id'] not in open_difficulties(user):
        raise ValueError('梦境首领不属于当前难度')
    return advance, pool


def validate_team(user: dict, boss_id: int, heroes: list[int]) -> None:
    """首领间禁止复用已占用角色，空槽位不参与重复判断。"""
    advance, _ = current_boss(user, boss_id)
    chosen = [hero for hero in heroes if hero]
    owned = {hero['id'] for hero in user['heroes']}
    if len(heroes) > 3 or len(set(chosen)) != len(chosen) or not set(chosen) <= owned:
        raise ValueError('梦境编队角色无效')
    records = advance_mode(user, advance['id'])['bosses']
    occupied = {hero for key, row in records.items() if key != str(boss_id)
                for hero in row.get('used_heroes', row.get('last_heroes', []))}
    if occupied & set(chosen):
        raise ValueError('梦境角色已被其他首领占用')


def reset_boss(user: dict, boss_id: int) -> None:
    """单首领重置清零积分和占用；已经领奖的难度不能再重置首领。"""
    advance, _ = current_boss(user, boss_id)
    if advance_mode(user, advance['id'])['claimed']:
        raise ValueError('梦境已领取积分奖励，不能重置首领')
    row = boss_record(user, advance['id'], boss_id)
    generation = row['generation'] + 1
    row.clear()
    row.update({'generation': generation, 'clear_times': 0, 'stars': [],
                'max_point': 0, 'last_heroes': [], 'used_heroes': []})


@lru_cache(maxsize=1)
def point_configs() -> dict:
    """仅提取选项数值字段，排除配置表的 all 等索引项。"""
    return read_client_data('''(function()
        local result={affix={},condition={}}
        for _,name in ipairs({'ActivityAffixPoolCfg','StageChallengeConditionPoolCfg'}) do
            local c=require(name)
            for _,id in ipairs(c.all) do
                local row=c[id]
                if name=='ActivityAffixPoolCfg' then result.affix[tostring(id)]=row.point
                else result.condition[tostring(id)]={point=row.point,condition=row.condition} end
            end
        end
        return result
    end)()''')


def prepare_battle(user: dict, common: dict) -> dict:
    """开战固定首领、难度、词缀与代次，结算不再读取后来修改的选项。"""
    from .challenge_data import boss_option_ids, challenge_catalog
    boss_id = common.get('index', 0)
    advance, pool = current_boss(user, boss_id)
    if user.get('boss_mode') != 2 or common['dest'] != pool['stage_id']:
        raise ValueError('梦境关卡与所选首领不符')
    if (common.get('battle_times') or 1) != 1:
        raise ValueError('扭曲梦境不支持多倍战斗')
    selections = [row for row in common['hero_list'] if row['hero_id']]
    if not selections or any(row['hero_type'] != 1 for row in selections):
        raise ValueError('扭曲梦境须使用已拥有角色')
    validate_team(user, boss_id, [row['hero_id'] for row in selections])
    saved = deepcopy(user.get('boss_affixes', {}).get(str(boss_id), {}))
    catalog = challenge_catalog()
    for key, pool_key, type_key in (('affix_index_list', 'affix_pool', 'advance_option_types'),
                                    ('time_index_list', 'time_pool', 'advance_time_types')):
        saved[key] = boss_option_ids(saved.get(key, []), pool[pool_key], catalog[type_key],
                                     legacy=not saved.get('uses_option_ids'))
    difficulty = saved.get('diffculty_index', 1)
    if not 1 <= difficulty <= len(advance['difficult_point']):
        raise ValueError('梦境难度无效')
    return {'period': advance_state(user)['period'], 'advance_id': advance['id'],
            'boss_id': boss_id, 'generation': boss_record(user, advance['id'], boss_id)['generation'],
            'options': saved, 'base_point': advance['difficult_point'][difficulty - 1]}


def validate_battle(user: dict, battle: dict) -> dict:
    """重置、换期及旧版无快照战斗在缓存应答和任何结算写入之前拒绝。"""
    snapshot = battle.get('dream')
    if not snapshot or snapshot['period'] != advance_state(user)['period']:
        raise ValueError('梦境战斗缺少当期快照，请重新开战')
    record = boss_record(user, snapshot['advance_id'], snapshot['boss_id'])
    if snapshot['generation'] != record['generation']:
        raise ValueError('梦境首领已重置，请重新开战')
    records = advance_mode(user, snapshot['advance_id'])['bosses']
    occupied = {hero for key, row in records.items() if key != str(snapshot['boss_id'])
                for hero in row.get('used_heroes', row.get('last_heroes', []))}
    if occupied & {row['hero_id'] for row in battle['common']['hero_list'] if row['hero_id']}:
        raise ValueError('梦境角色已被其他首领占用，请重新编队')
    return record


def battle_score(battle: dict) -> int:
    """胜利按开战选项计分，限时条件仅在有实际时长且达标时加分。"""
    snapshot = battle['dream']
    options, config = snapshot['options'], point_configs()
    score = snapshot['base_point'] + sum(config['affix'][str(option)]
                                        for option in options['affix_index_list'])
    milliseconds = battle['reported']['info'].get('2')
    for option in options['time_index_list']:
        row = config['condition'][str(option)]
        kind, limit = row['condition']
        if kind != 4:
            raise ValueError('梦境关卡条件尚未支持')
        if milliseconds is not None and 0 <= milliseconds <= limit * 1000:
            score += row['point']
    return score


def claim_points(user: dict, point: int | None = None) -> list[dict]:
    """单领与全领共用当期难度的积分事实，重复请求不重复发奖。"""
    from .battle_rewards import drop_config, roll_drops
    from .challenge_data import boss_advance
    advance = boss_advance(user)
    mode = advance_mode(user, advance['id'])
    if advance_state(user).get('legacy_claims'):
        raise ValueError('旧梦境领奖记录缺少难度归属，请换期后重新领奖')
    total = total_point(user, advance['id'])
    available = {threshold: drop for threshold, drop in advance['reward']
                 if total >= threshold and threshold not in mode['claimed']}
    selected = list(available) if point is None else [point]
    if not selected or any(threshold not in available for threshold in selected):
        raise ValueError('梦境积分不足、档位无效或已经领奖')
    rewards = [reward for threshold in selected
               for reward in roll_drops(drop_config(available[threshold]), 1)]
    mode['claimed'].extend(selected)
    mode['claimed'].sort()
    return rewards
