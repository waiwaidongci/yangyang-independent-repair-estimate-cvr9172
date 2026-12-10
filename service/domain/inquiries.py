"""纯计算：档案整批认单查询的自适应决策树。

每张查档单对应一个贝叶斯式的问答问题：若干种可能的整批认单记录（情形）按
往年批数加权，每次询问付出固定费用，按答复把剩余情形分区；目标是在最少费用
下把收件比例的上下限问到一致。所有费用均为整元，平均费用按往年批数加权，
全程用精确分数计算，避免浮点误差。
"""
from math import gcd

__all__ = ['Fraction', 'build_problem', 'solve', 'frontier_at', 'select_negotiated',
           'endpoints_of', 'min_resolvable_caps', 'cost_table']


class Fraction:
    """精确非负分数，序列化为 {"num": 整数, "den": 整数}。"""

    __slots__ = ('num', 'den')

    def __init__(self, num, den=1):
        if den <= 0 or num < 0:
            raise ValueError('fraction needs a nonnegative numerator and positive denominator')
        factor = gcd(num, den)
        self.num = num // factor
        self.den = den // factor

    def __add__(self, other):
        other = other if isinstance(other, Fraction) else Fraction(other)
        return Fraction(self.num * other.den + other.num * self.den, self.den * other.den)

    def __radd__(self, other):
        return self + other

    def __mul__(self, other):
        other = other if isinstance(other, Fraction) else Fraction(other)
        return Fraction(self.num * other.num, self.den * other.den)

    def __eq__(self, other):
        return isinstance(other, Fraction) and self.num * other.den == other.num * self.den

    def __lt__(self, other):
        return self.num * other.den < other.num * self.den

    def __le__(self, other):
        return self.num * other.den <= other.num * self.den

    def __gt__(self, other):
        return not self <= other

    def __ge__(self, other):
        return not self < other

    def __hash__(self):
        return hash((self.num, self.den))

    def __repr__(self):
        return f'{self.num}/{self.den}'

    def to_json(self):
        return {'num': self.num, 'den': self.den}


def _identifier(value, label):
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise ValueError(f'{label} must contain 1–64 characters')
    return value


def _positive_int(value, label):
    if type(value) is not int or value <= 0:
        raise ValueError(f'{label} must be a positive integer')
    return value


def _nonnegative_int(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f'{label} must be a nonnegative integer')
    return value


def _normalize_answer(value):
    """答复标签统一为字符串，数字与布尔值也用其规范文本形式表示。"""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and 1 <= len(value) <= 64:
        return value
    raise ValueError('each answer must be text, an integer or a boolean')


def build_problem(data):
    """校验并规整开单输入，返回内部问题描述。"""
    copies = data.get('copies')
    if not isinstance(copies, list) or not copies:
        raise ValueError('copies must be a nonempty array of counterfoil identifiers')
    copy_ids = [_identifier(str(item), 'copy') for item in copies]
    if len(set(copy_ids)) != len(copy_ids):
        raise ValueError('counterfoil identifiers must be unique')

    scenarios_raw = data.get('scenarios')
    if not isinstance(scenarios_raw, list) or not scenarios_raw:
        raise ValueError('scenarios must be a nonempty array')
    scenarios = []
    seen_ids = set()
    for position, raw in enumerate(scenarios_raw, 1):
        if not isinstance(raw, dict):
            raise ValueError(f'scenario {position} must be an object')
        sid = _identifier(str(raw.get('scenario', f's{position}')), 'scenario')
        if sid in seen_ids:
            raise ValueError(f'duplicate scenario identifier: {sid}')
        seen_ids.add(sid)
        weight = _positive_int(raw.get('weight', 1), 'weight')
        groups_raw = raw.get('groups')
        if not isinstance(groups_raw, list) or not groups_raw:
            raise ValueError(f'scenario {sid} needs at least one quote group')
        covered = []
        groups = []
        for group in groups_raw:
            if not isinstance(group, list) or not group:
                raise ValueError(f'scenario {sid} groups must be nonempty arrays')
            members = []
            for member in group:
                member_id = _identifier(str(member), 'group member')
                if member_id not in copy_ids:
                    raise ValueError(f'scenario {sid} references unknown counterfoil {member_id}')
                members.append(member_id)
            if len(set(members)) != len(members):
                raise ValueError(f'scenario {sid} repeats a counterfoil inside one group')
            covered.extend(members)
            groups.append(tuple(members))
        if sorted(covered) != sorted(copy_ids):
            raise ValueError(f'scenario {sid} must partition every counterfoil exactly once')
        statuses_raw = raw.get('statuses')
        if not isinstance(statuses_raw, list) or len(statuses_raw) != len(groups):
            raise ValueError(f'scenario {sid} needs one receipt status per quote group')
        statuses = []
        for status in statuses_raw:
            if status not in ('received', 'declined', 'pending'):
                raise ValueError(f'scenario {sid} status must be received, declined or pending')
            statuses.append(status)
        scenarios.append({'id': sid, 'weight': weight, 'groups': groups, 'statuses': statuses})

    questions_raw = data.get('questions')
    if not isinstance(questions_raw, list) or not questions_raw:
        raise ValueError('questions must be a nonempty array')
    questions = []
    seen_questions = set()
    for position, raw in enumerate(questions_raw, 1):
        if not isinstance(raw, dict):
            raise ValueError(f'question {position} must be an object')
        qid = _identifier(str(raw.get('question', f'q{position}')), 'question')
        if qid in seen_questions:
            raise ValueError(f'duplicate question identifier: {qid}')
        seen_questions.add(qid)
        asked_raw = raw.get('copies')
        if not isinstance(asked_raw, list) or not asked_raw:
            raise ValueError(f'question {qid} must name at least one counterfoil')
        asked = []
        for member in asked_raw:
            member_id = _identifier(str(member), 'copy')
            if member_id not in copy_ids:
                raise ValueError(f'question {qid} references unknown counterfoil {member_id}')
            asked.append(member_id)
        if len(set(asked)) != len(asked):
            raise ValueError(f'question {qid} repeats a counterfoil')
        fee = _positive_int(raw.get('fee'), f'question {qid} fee')
        answers_raw = raw.get('answers')
        if not isinstance(answers_raw, list) or not answers_raw:
            raise ValueError(f'question {qid} needs at least one answer record')
        answer_map = {}
        for record in answers_raw:
            if not isinstance(record, dict):
                raise ValueError(f'question {qid} answer records must be objects')
            label = _normalize_answer(record.get('answer'))
            if label in answer_map:
                raise ValueError(f'question {qid} lists answer {label} twice')
            targets = record.get('scenarios')
            if not isinstance(targets, list) or not targets:
                raise ValueError(f'question {qid} answer {label} needs scenarios')
            target_ids = [_identifier(str(item), 'scenario') for item in targets]
            if len(set(target_ids)) != len(target_ids):
                raise ValueError(f'question {qid} answer {label} repeats a scenario')
            unknown = [item for item in target_ids if item not in seen_ids]
            if unknown:
                raise ValueError(f'question {qid} answer {label} names unknown scenario {unknown[0]}')
            answer_map[label] = tuple(target_ids)
        covered_scenarios = [sid for targets in answer_map.values() for sid in targets]
        if sorted(covered_scenarios) != sorted(seen_ids) or len(covered_scenarios) != len(seen_ids):
            raise ValueError(f'question {qid} answers must partition every scenario exactly once')
        questions.append({'id': qid, 'copies': tuple(asked), 'fee': fee, 'answers': answer_map})
    return {'copies': tuple(copy_ids), 'scenarios': scenarios, 'questions': questions}


def endpoints_of(problem, scenario_ids):
    """给定剩余情形，返回独立报价最终收件比例的 (下限, 上限)，均为精确分数。"""
    low_num = low_den = high_num = high_den = None
    for scenario in problem['scenarios']:
        if scenario['id'] not in scenario_ids:
            continue
        total = len(scenario['groups'])
        received = sum(1 for status in scenario['statuses'] if status == 'received')
        pending = sum(1 for status in scenario['statuses'] if status == 'pending')
        low = Fraction(received, total)
        high = Fraction(received + pending, total)
        if low_num is None or low.num * low_den < low_num * low.den:
            low_num, low_den = low.num, low.den
        if high_num is None or high.num * high_den > high_num * high.den:
            high_num, high_den = high.num, high.den
    if low_num is None:
        raise ValueError('endpoints require at least one scenario')
    return Fraction(low_num, low_den), Fraction(high_num, high_den)


def _partitions(problem, question, scenario_ids):
    """一次询问在当前剩余情形上切出的非空答复分区。"""
    buckets = {}
    for label, targets in question['answers'].items():
        members = scenario_ids & set(targets)
        if members:
            buckets[label] = frozenset(members)
    return buckets


def _dominates(left, right):
    """left 的两个费用都不高于 right 且至少一项更低。"""
    return (left[0] <= right[0] and left[1] <= right[1]) and (left[0] < right[0] or left[1] < right[1])


def _prune(pairs):
    """保留帕累托前沿，并按 (最贵一批, 平均每批) 字典序排序。"""
    frontier = []
    for candidate in sorted(pairs, key=lambda item: (item[0], item[1])):
        if any(_dominates(kept, candidate) for kept in frontier):
            continue
        frontier = [kept for kept in frontier if not _dominates(candidate, kept)]
        frontier.append(candidate)
    return frontier


def solve(problem):
    """对全部可达情形子集求帕累托最优问法。

    返回 (plans, all_ids)：plans 以排序后的情形 id 元组为键，值为
    {"resolved": 布尔, "endpoints": [下限, 上限], "options": [候选问法…]}。
    每个候选问法含 question、fee、branches、worst（整数）、average（分数）。
    """
    scenarios = problem['scenarios']
    questions = problem['questions']
    all_ids = frozenset(item['id'] for item in scenarios)
    weights = {item['id']: item['weight'] for item in scenarios}
    total_weight = sum(weights.values())
    plans = {}
    # 自顶向下找出全部可达子集（含无法再切分的单情形叶子），再按大小自底向上。
    pending = [all_ids]
    ordered = []
    queued = set()
    while pending:
        current = pending.pop()
        if current in queued:
            continue
        queued.add(current)
        ordered.append(current)
        for question in questions:
            for members in _partitions(problem, question, current).values():
                if members != current and members not in queued:
                    pending.append(members)
    for state in sorted(ordered, key=lambda items: (len(items), tuple(sorted(items)))):
        low, high = endpoints_of(problem, state)
        entry = {'resolved': low == high,
                 'endpoints': [low.to_json(), high.to_json()], 'options': []}
        if not entry['resolved']:
            candidates = []
            for question in questions:
                partitions = _partitions(problem, question, state)
                # 切不开剩余情形的问法没有信息量，只会白花钱。
                if len(partitions) <= 1:
                    continue
                branch_weight = sum(weights[sid] for sid in state)
                continuation = Fraction(0)
                worst = 0
                branches = []
                for label, members in sorted(partitions.items()):
                    sub = plans[members]
                    sub_worst = question['fee'] + sub['worst']
                    sub_average = Fraction(question['fee']) + sub['average']
                    worst = max(worst, sub_worst)
                    weight = sum(weights[sid] for sid in members)
                    continuation = continuation + sub_average * Fraction(weight, branch_weight)
                    branches.append({'answer': label, 'scenarios': sorted(members),
                                     'state': tuple(sorted(members)),
                                     'worst': sub_worst, 'average': sub_average.to_json()})
                candidates.append({'question': question['id'], 'fee': question['fee'],
                                   'branches': branches, 'worst': worst, 'average': continuation})
            entry['options'] = _prune([(Fraction(item['worst']), item['average']) for item in candidates])
            entry['options'] = [{'worst': pair[0].num, 'average': pair[1],
                                 **next(choice for choice in candidates
                                        if choice['worst'] == pair[0].num and choice['average'] == pair[1])}
                                for pair in entry['options']]
        if not entry['resolved'] and not entry['options']:
            raise ValueError('the listed questions cannot distinguish every receipt ratio endpoint')
        entry['worst'] = 0 if entry['resolved'] else min(item['worst'] for item in entry['options'])
        entry['average'] = (Fraction(0) if entry['resolved']
                            else min(item['average'] for item in entry['options']))
        plans[state] = entry
    plans = {tuple(sorted(state)): entry for state, entry in plans.items()}
    root = plans[tuple(sorted(all_ids))]
    if not root['resolved'] and not root['options']:
        raise ValueError('the listed questions cannot distinguish every receipt ratio endpoint')
    return plans, all_ids, total_weight


def min_resolvable_caps(plans, all_ids):
    """能查清整批问题的最低（最贵一批上限, 平均每批上限）。"""
    root = plans[tuple(sorted(all_ids))]
    return root['worst'], root['average']


def frontier_at(plans, state):
    entry = plans[tuple(sorted(state))]
    if entry['resolved']:
        return [(0, Fraction(0))]
    return [(option['worst'], option['average']) for option in entry['options']]


def cost_table(plans, all_ids, max_cap):
    """回答每个整元上限 0..max_cap 下最便宜的可行问法。

    返回列表，每项含 cap、resolvable、worst、average 及选中的问法；
    钱不够时 resolvable 为 false 且不给出问法。
    """
    table = []
    root_state = tuple(sorted(all_ids))
    for cap in range(max_cap + 1):
        root = plans[root_state]
        if root['resolved']:
            table.append({'cap': cap, 'resolvable': True, 'worst': 0,
                          'average': Fraction(0).to_json(), 'question': None})
            continue
        feasible = [pair for pair in frontier_at(plans, all_ids) if pair[0] <= cap]
        if not feasible:
            table.append({'cap': cap, 'resolvable': False})
            continue
        worst, average = min(feasible, key=lambda pair: (pair[1], pair[0]))
        option = next(item for item in root['options']
                      if item['worst'] == worst and item['average'] == average)
        table.append({'cap': cap, 'resolvable': True, 'worst': worst,
                      'average': average.to_json(), 'question': option['question']})
    return table


def select_negotiated(plans, all_ids, boss_cap, accountant_cap):
    """在老板的每批最贵上限与会计的平均上限之间选一套问法。

    两边都守得住时取零超支；否则在帕累托前沿上按
    (总超支, 老板超支, 会计超支, 最贵费用, 平均费用) 取最省的一套，
    即若有另一套问法能让一边少超支而另一边不多掏，就换更省的。
    """
    boss_cap = _nonnegative_int(boss_cap, 'boss_cap')
    accountant_cap = _nonnegative_int(accountant_cap, 'accountant_cap')
    frontier = frontier_at(plans, all_ids)
    choices = []
    for worst, average in frontier:
        boss_over = max(0, worst - boss_cap)
        accountant_over_num = average.num - accountant_cap * average.den
        accountant_over = (Fraction(accountant_over_num, average.den) if accountant_over_num > 0
                           else Fraction(0))
        total_over = Fraction(boss_over) + accountant_over
        choices.append({'worst': worst, 'average': average, 'boss_overage': boss_over,
                        'accountant_overage': accountant_over, 'total_overage': total_over})
    choices.sort(key=lambda item: (item['total_overage'], item['boss_overage'],
                                   item['accountant_overage'], item['worst'], item['average']))
    picked = choices[0]
    root = plans[tuple(sorted(all_ids))]
    if root['resolved']:
        return {**picked, 'question': None, 'feasible': True}
    option = next(item for item in root['options']
                  if item['worst'] == picked['worst'] and item['average'] == picked['average'])
    return {**picked, 'question': option['question'],
            'feasible': picked['boss_overage'] == 0 and picked['accountant_overage'] == Fraction(0)}
