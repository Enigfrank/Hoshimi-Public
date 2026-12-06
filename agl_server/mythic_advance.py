"""黑区净化的期次词缀、普通层推送与终末层队伍。

黑区按周一/周四 05:00 刷新，8 组主属性词缀按 8 期循环，副 buff 按 4 期
循环。轮换沿用贡献者的候选规则；首次升级保留旧成绩，后续按明确期次重置。
"""

import time

from .server_clock import business_day


# 贡献者提供的期次词缀与推荐元素映射，后续期次按同一规则轮换。
MYTHIC_PERIOD_BASE = 1767214800  # 2026-01-01 05:00 CST，周期序号基准
MYTHIC_PERIOD_SECONDS = 302400    # 3.5 天，仅用于把周一/周四周期映射成连续编号


def _affix(affix_id: int, level: int, type_: int = 0) -> dict:
    """构造客户端词缀的编号、等级和类型字段。"""
    return {'id': affix_id, 'level': level, 'type': type_}


# 8 组主属性对。每组顺序固定：Lv10 主属性、Lv5 副属性、第三格机制。
# 第三格、劣势三件套、Ω 团队 buff 是 4 期一轮，所以每两组会共用同一副buff。
MYTHIC_BUFF_GROUPS = {
    'G1': {  # 物理 / 冰
        'superiority': [_affix(411, 10), _affix(414, 5), _affix(177, 1, 3)],
        'inferiority': [_affix(121, 3), _affix(228, 1, 3), _affix(229, 1, 3)],
        'ultimate': [_affix(441, 7), _affix(9692, 1), _affix(9682, 1, 3)],
        'recommend': [1, 4],
    },
    'G2': {  # 冰 / 物理
        'superiority': [_affix(414, 10), _affix(411, 5), _affix(178, 1, 3)],
        'inferiority': [_affix(122, 3), _affix(230, 1, 3), _affix(255, 1, 3)],
        'ultimate': [_affix(441, 7), _affix(9692, 1), _affix(9683, 1, 3)],
        'recommend': [1, 4],
    },
    'G3': {  # 火 / 水
        'superiority': [_affix(412, 10), _affix(413, 5), _affix(183, 1, 3)],
        'inferiority': [_affix(127, 3), _affix(231, 1, 3), _affix(257, 1, 3)],
        'ultimate': [_affix(442, 7), _affix(9692, 1), _affix(9684, 1, 3)],
        'recommend': [2, 3],
    },
    'G4': {  # 水 / 火
        'superiority': [_affix(413, 10), _affix(412, 5), _affix(175, 1, 3)],
        'inferiority': [_affix(154, 3), _affix(234, 1, 3), _affix(258, 1, 3)],
        'ultimate': [_affix(442, 7), _affix(9692, 1), _affix(9686, 1, 3)],
        'recommend': [2, 3],
    },
    'G5': {  # 雷 / 风
        'superiority': [_affix(415, 10), _affix(416, 5), _affix(177, 1, 3)],
        'inferiority': [_affix(121, 3), _affix(228, 1, 3), _affix(229, 1, 3)],
        'ultimate': [_affix(443, 7), _affix(9692, 1), _affix(9682, 1, 3)],
        'recommend': [5, 6],
    },
    'G6': {  # 风 / 雷
        'superiority': [_affix(416, 10), _affix(415, 5), _affix(178, 1, 3)],
        'inferiority': [_affix(122, 3), _affix(230, 1, 3), _affix(255, 1, 3)],
        'ultimate': [_affix(443, 7), _affix(9692, 1), _affix(9683, 1, 3)],
        'recommend': [5, 6],
    },
    'G7': {  # 光 / 暗
        'superiority': [_affix(417, 10), _affix(418, 5), _affix(183, 1, 3)],
        'inferiority': [_affix(127, 3), _affix(231, 1, 3), _affix(257, 1, 3)],
        'ultimate': [_affix(444, 7), _affix(9692, 1), _affix(9684, 1, 3)],
        'recommend': [7, 8],
    },
    'G8': {  # 暗 / 光
        'superiority': [_affix(418, 10), _affix(417, 5), _affix(175, 1, 3)],
        'inferiority': [_affix(154, 3), _affix(234, 1, 3), _affix(258, 1, 3)],
        'ultimate': [_affix(444, 7), _affix(9692, 1), _affix(9686, 1, 3)],
        'recommend': [7, 8],
    },
}

MYTHIC_BUFF_GROUP_ORDER = ('G1', 'G2', 'G3', 'G4', 'G5', 'G6', 'G7', 'G8')
# 92 期是 G3，所以 93 是 G4；锚点 90 让 92 落到下标 2。
MYTHIC_BUFF_GROUP_ANCHOR = 90


def mythic_variant(cycle: int) -> dict:
    """按 8 期主属性循环取词缀组；副buff 已经按 4 期节奏编在组内。"""
    index = (int(cycle) - MYTHIC_BUFF_GROUP_ANCHOR) % len(MYTHIC_BUFF_GROUP_ORDER)
    return MYTHIC_BUFF_GROUPS[MYTHIC_BUFF_GROUP_ORDER[index]]


def mythic_period_start(now: int | None = None) -> int:
    """返回当前黑区周期起点：东八区最近一个周一/周四 05:00。"""
    now = int(time.time()) if now is None else int(now)
    day = business_day(now)
    weekday = (day + 3) % 7  # 0=周一，3=周四，其余为周二/三/五/六/日
    if weekday in (0, 3):
        start_day = day
    elif weekday in (1, 2):
        start_day = day - weekday
    else:
        start_day = day - (weekday - 3)
    return start_day * 86400 - 10800  # 05:00 CST = 前一日 21:00 UTC


def mythic_next_start(now: int | None = None) -> int:
    """返回当前黑区周期的下一次刷新：周一档 +3 天，周四档 +4 天。"""
    start = mythic_period_start(now)
    weekday = ((start + 10800) // 86400 + 3) % 7
    return start + (3 if weekday == 0 else 4) * 86400


def mythic_cycle(now: int | None = None) -> int:
    """把周一/周四周期按候选日期锚点映射成连续期次号。"""
    return (mythic_period_start(now) - MYTHIC_PERIOD_BASE) // MYTHIC_PERIOD_SECONDS


def _clear_mythic_period_progress(user: dict) -> None:
    """清理当期成绩和领奖并使旧战斗失效，保留解锁及终末内部难度。"""
    # 官服刷新后 44019.difficulty 回到 0，等玩家重新选档；内部外层难度
    # 也归 0，否则刷新后再点 Ω 会走“同难度”分支而收不到 44023。
    user['mythic_page_difficulty'] = 0
    user['mythic_difficulty'] = 0
    user['mythic_star_rewards'] = {}
    user['mythic_final_rewards'] = []
    user['mythic_final_cleared'] = []
    user['mythic_final_runs'] = {}
    for key in list(user.get('battle_progress', {})):
        if key.startswith('11:') or key.startswith('35:'):
            user['battle_progress'].pop(key, None)
    battle = user.get('battle_session')
    if battle and battle['common']['type'] in (11, 35):
        battle['period_expired'] = True


def mythic_period_state(user: dict, now: int | None = None) -> int:
    """首次升级保留旧成绩，此后跨期清理；关卡编号不能用于推断旧档期次。"""
    cycle = mythic_cycle(now)
    saved = user.get('mythic_cycle')
    if saved is None:
        user['mythic_cycle'] = cycle
        user.setdefault('mythic_page_difficulty', int(user.get('mythic_difficulty', 1)))
        return cycle
    if int(saved) != cycle:
        user['mythic_cycle'] = cycle
        _clear_mythic_period_progress(user)
    return cycle


def select_mythic_difficulty(user: dict, requested: int) -> None:
    """校验外层切档和领奖锁，清理非目标普通成绩并更新旧战斗失效代次。"""
    from .challenge_data import challenge_catalog
    mythic_period_state(user)
    rows = challenge_catalog()['mythic']
    normal = next((row for row in rows if row['id'] == requested), None)
    if requested != 1001 and normal is None:
        raise ValueError('黑区难度无效')
    if any(user.get('mythic_star_rewards', {}).values()) or user.get('mythic_final_rewards'):
        raise ValueError('黑区领奖后不可切换外层难度')
    old = user.get('mythic_difficulty', 1)
    old_page = user.get('mythic_page_difficulty', old)
    if normal is not None:
        if requested != old:
            keep = {normal['main_partition'], *normal['sub_partition_list']}
            records = user.get('battle_progress', {})
            for row in rows:
                for partition in (row['main_partition'], *row['sub_partition_list']):
                    if partition not in keep:
                        records.pop(f'11:{partition}', None)
        user['mythic_difficulty'] = requested
    user['mythic_page_difficulty'] = requested
    if requested != old_page:
        user['mythic_selection_serial'] = user.get('mythic_selection_serial', 0) + 1


def prepare_mythic_battle(user: dict, common: dict, now: int | None = None) -> dict:
    """先刷新期次，再固定开战期次；普通关卡必须属于当前已选难度。"""
    from .challenge_data import challenge_catalog
    snapshot = {'cycle': mythic_period_state(user, now)}
    if common['type'] == 11:
        difficulty = user.get('mythic_difficulty', 1)
        page = user.get('mythic_page_difficulty', difficulty)
        normal = next((row for row in challenge_catalog()['mythic'] if row['id'] == difficulty), None)
        if (normal is None or page != difficulty
                or common['dest'] not in (normal['main_partition'], *normal['sub_partition_list'])):
            raise ValueError('黑区关卡不属于当前难度，请重新选择难度')
        snapshot.update(difficulty=difficulty, selection_serial=user.get('mythic_selection_serial', 0))
    return snapshot


def validate_mythic_battle(user: dict, battle: dict, now: int | None = None) -> None:
    """在缓存返回和业务写入前拒绝旧期、切档及缺少开战快照的黑区战斗。"""
    from .challenge_data import challenge_catalog
    cycle = mythic_period_state(user, now)
    snapshot = battle.get('mythic')
    if not snapshot or snapshot['cycle'] != cycle:
        raise ValueError('黑区战斗已跨期或缺少快照，请重新开战')
    if battle['common']['type'] == 11:
        difficulty = user.get('mythic_difficulty', 1)
        if (snapshot['selection_serial'] != user.get('mythic_selection_serial', 0)
                or snapshot['difficulty'] != difficulty
                or user.get('mythic_page_difficulty', difficulty) != difficulty):
            raise ValueError('黑区难度已切换，请重新开战')
    else:
        final = next(row for row in challenge_catalog()['final'] if row['id'] == battle['final_difficulty'])
        teams = mythic_final_teams(final, cycle)
        index = battle.get('final_team_index', battle['common']['dest'])
        if not 1 <= index <= len(teams) or battle['config']['id'] not in teams[index - 1]:
            raise ValueError('终末黑区路线已变更，请重新开战')


def mythic_normal_push(user: dict, difficulty: int) -> dict:
    """按当前普通难度生成 44009；只回本难度的分区和星级。"""
    from .battle_progress import progress
    from .challenge_data import challenge_catalog
    normal = next((x for x in challenge_catalog()['mythic'] if x['id'] == difficulty), None)
    if normal is None:
        return {'clear_partition_id_list': [], 'main_partition_star_list': [],
                'star_reward_provide_list': []}
    cleared = [partition for partition in (normal['main_partition'], *normal['sub_partition_list'])
               if progress(user, 11, partition).get('clear_times')]
    stars = progress(user, 11, normal['main_partition']).get('stars', [])
    return {'clear_partition_id_list': cleared,
            'main_partition_star_list': list(stars),
            'star_reward_provide_list': list(user.get('mythic_star_rewards', {}).get(str(difficulty), []))}


def mythic_final_teams(final: dict, cycle: int | None = None) -> list[list[int]]:
    """按 team_num 还原终末黑区实际队伍；官服 Ω 1-19 为 1 队，20-30 为 2 队。"""
    team_num = int(final.get('team_num') or 1)
    groups = [list(group) for group in (final.get('stage_list') or []) if group]
    if not groups:
        return []
    if team_num <= 1:
        return [[groups[0][0]]]
    if len(groups) == 1:
        return [[stage] for stage in groups[0][:team_num]]
    # 20/25/27/30 的配置有 4 组冗余行。官服只在“周四档”换组，周一档沿用同一组：
    # 93(周一)→3028053/54，94(周四)→3028055/56，95(周一)→3028055/56。
    # 期次号奇偶即周一/周四，故按 cycle//2 映射到周序，再加固定偏移对齐到第2组起。
    cycle = mythic_cycle() if cycle is None else cycle
    index = (int(cycle) // 2 + 3) % 4
    if index >= len(groups):
        index = len(groups) - 1
    return [[stage] for stage in groups[index][:team_num]]


def mythic_affix_pack(cycle: int, now: int | None = None) -> dict:
    """生成 44007 的词缀、推荐队伍与下次刷新时间。"""
    variant = mythic_variant(cycle)
    return {'superiority_affix_list': variant['superiority'],
            'inferiority_affix_list': variant['inferiority'],
            'mythic_ultimate_affix_list': variant['ultimate'],
            'recommend_team': variant['recommend'],
            'next_refresh_timestamp': mythic_next_start(now)}


def mythic_final_stage_list(finals: list, cycle: int) -> dict:
    """生成 44021 的终末黑区关卡表，每档按当期队伍取首关。"""
    return {'stage_list': [{'difficulty_id': final['id'],
                            'stage_id': [team[0] for team in mythic_final_teams(final, cycle)]}
                           for final in finals]}


def mythic_final_push(user: dict, final: dict, difficulty_id: int, cycle: int,
                      unlocked: list[int]) -> dict:
    """生成 44023 的终末黑区进度与领奖状态。"""
    teams = mythic_final_teams(final, cycle)
    runs = user.get('mythic_final_runs', {}).get(str(difficulty_id), {})
    single_team = len(teams) == 1
    push = {
        'difficulty_id_can_choose': unlocked, 'now_difficulty': difficulty_id,
        'is_new_difficulty': False,
        'challenge_info': [
            {'team_id': 0 if single_team else index,
             'clear_state': int(all(stage in runs.get(str(index), {}).get('stages', [])
                                    for stage in team)),
             'use_time': runs.get(str(index), {}).get('use_time', 0)
                         if team[0] in runs.get(str(index), {}).get('stages', []) else 0}
            for index, team in enumerate(teams, 1)],
    }
    if user.get('mythic_final_rewards'):
        push['receive_reward'] = user['mythic_final_rewards']
    if user.get('mythic_final_cleared'):
        push['clear_list'] = user['mythic_final_cleared']
    return push
