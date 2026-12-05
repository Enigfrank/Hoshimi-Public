"""介质攫取的业务时间、有效战绩与原子领奖校验。"""

import datetime
from functools import lru_cache
import time

from .battle_rewards import grant_rewards
from .gameplay_protocol import read_client_data
from .server_clock import business_day, refresh_hour

BUSINESS_TIMEZONE = datetime.timezone(datetime.timedelta(hours=8))


@lru_cache(maxsize=1)
def seizure_settings() -> dict:
    """增益刷新日和积分倍率从匹配客户端配置读取。"""
    return read_client_data("""(function()
        local g=require('GameSetting')
        return {resetting=g.seizure_affix_resetting.value,rates=g.seizure_integral_times.value}
    end)()""")


def effective_datetime(now: int) -> datetime.datetime:
    """以北京时间和客户端每日刷新小时计算玩法业务日期。"""
    return datetime.datetime.fromtimestamp(now, BUSINESS_TIMEZONE) - datetime.timedelta(hours=refresh_hour())


def seizure_week_key(now: int) -> int:
    """保留候选 PR 的周四周期；确切周界仍须官服换期报文验证。"""
    value = effective_datetime(now)
    start = (value - datetime.timedelta(days=(value.weekday() - 3) % 7)).replace(
        hour=refresh_hour(), minute=0, second=0, microsecond=0)
    return int(start.timestamp())


def seizure_challenge_rate(now: int) -> float:
    """倍率按业务日读取配置，不取宿主机星期。"""
    return dict(seizure_settings()['rates'])[effective_datetime(now).isoweekday()]


def next_seizure_affix_refresh(now: int) -> int:
    """按配置中的周一/周六刷新点计算固定的下一次增益刷新。"""
    value = datetime.datetime.fromtimestamp(now, BUSINESS_TIMEZONE)
    candidates = []
    for weekday, hour in seizure_settings()['resetting']:
        target = (value + datetime.timedelta(days=(weekday - value.isoweekday()) % 7)).replace(
            hour=hour, minute=0, second=0, microsecond=0)
        if target.timestamp() <= now:
            target += datetime.timedelta(days=7)
        candidates.append(int(target.timestamp()))
    return min(candidates)


@lru_cache(maxsize=1)
def seizure_rewards() -> list:
    """奖励阈值与道具使用客户端配置。"""
    return read_client_data("""(function()
        local c=require('EquipSeizurePointRewardCfg'); local result={}
        for _,id in ipairs(c.all) do result[#result+1]=c[id] end
        return result
    end)()""")


def seizure_state(user: dict, now: int | None = None) -> dict:
    """跨日清今日最高分，跨周清累计分和领奖事实，读取不重复累计。"""
    now = int(time.time()) if now is None else now
    state = user.setdefault('equip_seizure', {})
    state.setdefault('today_max_score', 0)
    state.setdefault('sum_score', 0)
    state.setdefault('got_reward_id_list', [])
    if state.get('day') != business_day(now):
        state.update(day=business_day(now), today_max_score=0)
    if state.get('week_key') != seizure_week_key(now):
        state.update(week_key=seizure_week_key(now), sum_score=0, got_reward_id_list=[])
    return state


def seizure_data(user: dict, now: int | None = None) -> dict:
    """登录与增量推送共用存档数据，不从未完成的旧战斗补写积分。"""
    from .challenge_data import challenge_catalog
    now = int(time.time()) if now is None else now
    state = seizure_state(user, now)
    stages = challenge_catalog()['seizure']
    stage_id = state.get('stage_id') or stages[0]
    if stage_id not in stages:
        raise ValueError('介质攫取存档关卡无效')
    state['stage_id'] = stage_id
    element = stages.index(stage_id) % 8
    return {'stage_id': stage_id, 'challenge_rate': seizure_challenge_rate(now),
            'affix_info': {'affix_id_list': [9201 + element, 9215 + element, 9210],
                           'refresh_timestamp': next_seizure_affix_refresh(now)},
            'today_max_score': state['today_max_score'], 'sum_score': state['sum_score'],
            'got_reward_id_list': list(state['got_reward_id_list']),
            'refresh_timestamp': seizure_week_key(now) + 7 * 86400}


def prepare_battle(user: dict, common: dict, now: int | None = None) -> dict:
    """开战固定当前关卡、业务日、周界和倍率，拒绝非当期关卡及多倍战斗。"""
    now = int(time.time()) if now is None else now
    data = seizure_data(user, now)
    if common['dest'] != data['stage_id'] or (common.get('battle_times') or 1) != 1:
        raise ValueError('介质攫取关卡或战斗倍率无效')
    return {'day': business_day(now), 'week_key': seizure_week_key(now),
            'stage_id': data['stage_id'], 'rate': data['challenge_rate']}


def validate_battle(user: dict, battle: dict, now: int | None = None) -> dict:
    """跨刷新点和无开战快照的旧战斗在结算及复用缓存前拒绝。"""
    now = int(time.time()) if now is None else now
    snapshot = battle.get('seizure')
    state = seizure_state(user, now)
    if (not snapshot or snapshot['day'] != state['day']
            or snapshot['week_key'] != state['week_key']
            or snapshot['stage_id'] != state.get('stage_id')):
        raise ValueError('介质攫取战斗已跨期或缺少快照，请重新开战')
    return state


def seizure_wave_count(info: dict) -> int:
    """只接受实际波次字段 15；字段 14 的关卡总波数仅用于限界。"""
    reached, total = info.get('15'), info.get('14')
    if (not isinstance(reached, list) or len(reached) < 2
            or not isinstance(total, list) or len(total) < 2):
        return 0
    wave, limit = reached[1], total[1]
    if type(wave) is not int or type(limit) is not int or not 1 <= limit <= 100 or not 1 <= wave <= limit + 1:
        return 0
    return min(wave, limit)


def seizure_residual(wave_count: int) -> int:
    """波次三档残余：20–39 波按 5 波一段逐波爬坡，40 波入口 100、41 波起 200。

    由 3070116 的 20→43 波共 22 个波次实测反推，3070117/3070119/3070121
    在 20/21/22/25/26/36/41/42/43 波复用复核，逐局零偏差。
    """
    if wave_count < 20:
        return 0
    if wave_count >= 40:
        return 100 if wave_count == 40 else 200
    tier = max(t for t in (20, 25, 30, 35) if t <= wave_count)
    index = wave_count - tier
    step = index * 100 if tier == 20 else (index + 1) * 100
    return min(500, step)


def calc_equip_seizure_score(wave_count: int) -> int:
    """按官服波次计分：每波 300，加波次三档与段内残余，41 波后逐波递增。

    59 局官服 35013 回放逐局零偏差；档位 20/25/30/35/40 分别 +500/+1000/
    +500/+500/+500，残余见 seizure_residual。
    """
    if wave_count <= 0:
        return 0
    score = wave_count * 300
    for tier, bonus in ((20, 500), (25, 1000), (30, 500), (35, 500), (40, 500)):
        if wave_count >= tier:
            score += bonus
    if wave_count > 41:
        score += (wave_count - 41) * 100
    score += seizure_residual(wave_count)
    return min(24000, max(300, score))


def settle_equip_seizure(user: dict, battle: dict, result: int | None = None,
                         info: dict | None = None, now: int | None = None) -> dict:
    """有效波次才记分，同日仅累计最高分增量，同一战斗只结算一次。"""
    now = int(time.time()) if now is None else now
    state = validate_battle(user, battle, now)
    if battle.get('seizure_settlement') is not None:
        return battle['seizure_settlement']
    report = battle.get('reported') or {}
    result = report.get('result', 0) if result is None else result
    info = report.get('info', {}) if info is None else info
    waves = seizure_wave_count(info)
    valid = result == 1 and waves > 0
    raw_score = calc_equip_seizure_score(waves) if valid else 0
    score = round(raw_score * battle['seizure']['rate'])
    if valid:
        previous = state['today_max_score']
        state['today_max_score'] = max(previous, score)
        state['sum_score'] += max(0, score - previous)
    settlement = {'battle_id': battle['id'], 'score': score, 'raw_score': raw_score,
                  'waves': waves, 'is_valid': valid, 'today_max_score': state['today_max_score'],
                  'sum_score': state['sum_score'], 'challenge_rate': battle['seizure']['rate']}
    battle['seizure_settlement'] = settlement
    return settlement


def claim_equip_seizure_rewards(user: dict, id_list: list, now: int | None = None) -> dict:
    """整批验证后才发奖，非法/未达标/重复档位不产生部分领取。"""
    state = seizure_state(user, now)
    catalog = {row['id']: row for row in seizure_rewards()}
    if not id_list or len(set(id_list)) != len(id_list):
        raise ValueError('介质攫取奖励档位无效')
    if any(reward_id not in catalog or reward_id in state['got_reward_id_list']
           or state['sum_score'] < catalog[reward_id]['need'] for reward_id in id_list):
        raise ValueError('介质攫取积分不足、档位无效或已经领奖')
    totals = {}
    for reward_id in id_list:
        for item, amount in catalog[reward_id]['reward_item_list']:
            totals[item] = totals.get(item, 0) + amount
    rewards = [{'id': item, 'num': amount} for item, amount in totals.items()]
    grant_rewards(user, rewards)
    state['got_reward_id_list'] = sorted(state['got_reward_id_list'] + id_list)
    return {'result': 0, 'reward_list': rewards}
