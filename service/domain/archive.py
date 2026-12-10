"""查档单：柜员与档案室共用单号的自适应询问流程。

一张单对应 inquiries.build_problem 描述的整批认单问题。开单时预算出全部可达
状态下的帕累托最优问法并随单存档；接件、答复、更正都凭原单号续查，已花费用
始终计入每批上限与平均费用，接件号回读幂等且不重复收费。
"""
import json

from ..codec import encode
from ..errors import ServiceError
from .editions import identifier, integer
from . import inquiries

OPEN = 'open'          # 已开单，当前没有在途询问
AWAITING = 'awaiting'  # 档案室已接件，等待答复
RESOLVED = 'resolved'  # 收件比例上下限已经一致
HALTED = 'halted'      # 答复或更正后剩余情形为空，停开下一笔

ACTIONS = ('open-archive-ticket', 'accept-archive-inquiry', 'answer-archive-inquiry',
           'correct-archive-ticket', 'read-archive-ticket')


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS archive_ticket(
        ticket TEXT PRIMARY KEY,
        state TEXT NOT NULL CHECK(state IN ('open','awaiting','resolved','halted')),
        problem TEXT NOT NULL,
        plans TEXT NOT NULL,
        remaining TEXT NOT NULL,
        spent INTEGER NOT NULL,
        boss_cap INTEGER,
        accountant_cap INTEGER,
        chosen_policy TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS archive_acceptance(
        ticket TEXT NOT NULL, seq INTEGER NOT NULL, question TEXT NOT NULL,
        copies TEXT NOT NULL, fee INTEGER NOT NULL, cap INTEGER NOT NULL,
        accepted_at INTEGER NOT NULL, answer TEXT, answered_at INTEGER,
        PRIMARY KEY(ticket, seq),
        FOREIGN KEY(ticket) REFERENCES archive_ticket(ticket)
    )''')


def _problem_from_json(raw):
    """JSON 往返把元组变成了列表，这里还原求解器期望的内部结构。"""
    return {'copies': tuple(raw['copies']),
            'scenarios': [{'id': item['id'], 'weight': item['weight'],
                           'groups': [tuple(group) for group in item['groups']],
                           'statuses': item['statuses']} for item in raw['scenarios']],
            'questions': [{'id': item['id'], 'copies': tuple(item['copies']), 'fee': item['fee'],
                           'answers': {label: tuple(targets)
                                       for label, targets in item['answers'].items()}}
                          for item in raw['questions']]}


def _load(row):
    return {**_problem_from_json(json.loads(row['problem'])), '_ticket': row['ticket'],
            '_state': row['state'],
            '_plans': _plans_from_json(json.loads(row['plans'])),
            '_remaining': frozenset(json.loads(row['remaining'])), '_spent': row['spent'],
            '_boss_cap': row['boss_cap'], '_accountant_cap': row['accountant_cap'],
            '_chosen': json.loads(row['chosen_policy']) if row['chosen_policy'] else None}


def _state_key(scenario_ids):
    return tuple(sorted(scenario_ids))


def _json_safe(value):
    if isinstance(value, inquiries.Fraction):
        return value.to_json()
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _plans_to_json(plans):
    """元组状态键转为字符串键、Fraction 转为普通对象后再存档。"""
    return {json.dumps(list(state)): _json_safe(entry) for state, entry in plans.items()}


def _fraction(value):
    if isinstance(value, inquiries.Fraction):
        return value
    return inquiries.Fraction(value['num'], value['den'])


def _restore_entry(entry):
    entry = dict(entry)
    entry['average'] = _fraction(entry['average'])
    entry['options'] = [dict(option, average=_fraction(option['average']),
                             branches=[dict(branch, average=_fraction(branch['average']))
                                       for branch in option['branches']])
                        for option in entry['options']]
    return entry


def _plans_from_json(raw):
    return {tuple(json.loads(state)): _restore_entry(entry) for state, entry in raw.items()}


def _entry(loaded):
    return loaded['_plans'][_state_key(loaded['_remaining'])]


def _policy_choice(loaded):
    """按开单时定下的问法（老板/会计谈判结果或默认最省问法）取下一笔。"""
    entry = _entry(loaded)
    if entry['resolved']:
        return None
    chosen = loaded['_chosen']
    if chosen is not None:
        option = next((item for item in entry['options'] if item['question'] == chosen), None)
        if option is not None:
            return option
    # 默认采用当前状态下帕累托前沿中平均费用最省、再取最贵费用最低的问法。
    return sorted(entry['options'], key=lambda item: (item['average'], item['worst']))[0]

def _question(problem, question_id):
    return next(item for item in problem['questions'] if item['id'] == question_id)


def _option_json(option):
    return {'question': option['question'], 'fee': option['fee'], 'worst': option['worst'],
            'average': option['average'], 'branches': option['branches']}


def _summary(loaded):
    entry = _entry(loaded)
    low, high = entry['endpoints']
    return {'state': loaded['_state'], 'remaining_scenarios': sorted(loaded['_remaining']),
            'spent': loaded['_spent'],
            'receipt_ratio': {'minimum': _json_safe(low), 'maximum': _json_safe(high)},
            'resolved': entry['resolved']}


def open_ticket(db, data):
    ticket = identifier(data['ticket'], 'ticket')
    if db.execute('SELECT 1 FROM archive_ticket WHERE ticket=?', (ticket,)).fetchone():
        raise ServiceError(409, 'ticket_exists', 'Open a new ticket under a new number')
    problem_raw = inquiries.build_problem(data)
    plans, all_ids, total_weight = inquiries.solve(problem_raw)
    boss_cap = data.get('boss_cap')
    accountant_cap = data.get('accountant_cap')
    caps = {}
    if boss_cap is not None:
        caps['boss_cap'] = integer(boss_cap, 'boss_cap')
    if accountant_cap is not None:
        caps['accountant_cap'] = integer(accountant_cap, 'accountant_cap')
    chosen = None
    negotiation = None
    if boss_cap is not None and accountant_cap is not None:
        negotiation = inquiries.select_negotiated(plans, all_ids, caps['boss_cap'],
                                                  caps['accountant_cap'])
        chosen = negotiation['question']
    max_cap = integer(data.get('max_cap', 0), 'max_cap')
    table = inquiries.cost_table(plans, all_ids, max_cap)
    root = plans[tuple(sorted(all_ids))]
    initial_state = RESOLVED if root['resolved'] else OPEN
    problem_json = json.loads(encode(problem_raw))
    row = {'ticket': ticket, 'state': initial_state, 'problem': encode(problem_json),
           'plans': encode(_plans_to_json(plans)), 'remaining': encode(sorted(all_ids)), 'spent': 0,
           'boss_cap': caps.get('boss_cap'), 'accountant_cap': caps.get('accountant_cap'),
           'chosen_policy': encode(chosen) if chosen is not None else None}
    db.execute('INSERT INTO archive_ticket VALUES(:ticket,:state,:problem,:plans,:remaining,'
               ':spent,:boss_cap,:accountant_cap,:chosen_policy,CURRENT_TIMESTAMP)', row)
    next_question = _policy_choice({**problem_raw, '_plans': plans,
                                    '_remaining': all_ids, '_spent': 0,
                                    '_boss_cap': caps.get('boss_cap'),
                                    '_accountant_cap': caps.get('accountant_cap'), '_chosen': chosen})
    result = {'ticket': ticket, 'state': initial_state, 'total_weight': total_weight,
              'min_worst': root['worst'], 'min_average': root['average'].to_json(),
              'cap_table': _json_safe(table),
              'next': None if next_question is None else _option_json(next_question)}
    if negotiation is not None:
        result['negotiation'] = {key: (value.to_json() if isinstance(value, inquiries.Fraction) else value)
                                 for key, value in negotiation.items()}
    return _json_safe(result)


def _fetch(db, ticket):
    row = db.execute('SELECT * FROM archive_ticket WHERE ticket=?', (ticket,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_ticket', 'The archive ticket does not exist')
    return row


def accept_inquiry(db, data):
    ticket = identifier(data['ticket'], 'ticket')
    at = integer(data['at'], 'at')
    row = _fetch(db, ticket)
    if row['state'] == AWAITING:
        raise ServiceError(409, 'inquiry_open', 'Wait for the outstanding inquiry to be answered')
    if row['state'] in (RESOLVED, HALTED):
        raise ServiceError(409, 'ticket_closed', 'No further inquiry can be opened on this ticket')
    loaded = _load(row)
    option = _policy_choice(loaded)
    if option is None:
        raise ServiceError(409, 'ticket_resolved', 'The endpoints already agree')
    question = _question(loaded, option['question'])
    seq = db.execute('SELECT coalesce(max(seq),0)+1 FROM archive_acceptance WHERE ticket=?',
                     (ticket,)).fetchone()[0]
    # 向老板承诺的最贵一批费用：该问法在当前状态下的最坏路径总费用（含本笔）。
    cap = option['worst']
    db.execute('INSERT INTO archive_acceptance VALUES(?,?,?,?,?,?,?,?,?)',
               (ticket, seq, question['id'], encode(list(question['copies'])), question['fee'],
                cap, at, None, None))
    db.execute('UPDATE archive_ticket SET state=? WHERE ticket=?', (AWAITING, ticket))
    return {'ticket': ticket, 'seq': seq, 'state': AWAITING, 'question': question['id'],
            'copies': list(question['copies']), 'fee': question['fee'], 'cap': cap, 'accepted_at': at}


def answer_inquiry(db, data):
    ticket = identifier(data['ticket'], 'ticket')
    seq = integer(data['seq'], 'seq', 1)
    at = integer(data['at'], 'at')
    answer = inquiries._normalize_answer(data['answer'])
    row = _fetch(db, ticket)
    acceptance = db.execute('SELECT * FROM archive_acceptance WHERE ticket=? AND seq=?',
                            (ticket, seq)).fetchone()
    if acceptance is None:
        raise ServiceError(404, 'unknown_acceptance', 'The acceptance number does not exist')
    if acceptance['answer'] is not None:
        # 重试不重复收费，回读当时记录，并附上单据当前状态。
        if acceptance['answer'] != answer:
            raise ServiceError(409, 'answer_conflict', 'This acceptance already carries another answer')
        result = _readback(db, row, acceptance)
        result.update(_summary(_load(row)))
        return _json_safe(result)
    if row['state'] != AWAITING:
        raise ServiceError(409, 'ticket_not_awaiting', 'No inquiry is awaiting an answer')
    loaded = _load(row)
    question = _question(loaded, acceptance['question'])
    targets = question['answers'].get(answer)
    if targets is None:
        raise ServiceError(422, 'unknown_answer', 'This answer is not listed for the question')
    remaining = loaded['_remaining'] & frozenset(targets)
    db.execute('UPDATE archive_acceptance SET answer=?, answered_at=? WHERE ticket=? AND seq=?',
               (answer, at, ticket, seq))
    spent = loaded['_spent'] + acceptance['fee']
    if not remaining:
        state = HALTED
        db.execute('UPDATE archive_ticket SET state=?, remaining=?, spent=? WHERE ticket=?',
                   (state, encode([]), spent, ticket))
        return {'ticket': ticket, 'seq': seq, 'state': HALTED, 'spent': spent,
                'note': 'answer matches none of the remaining records; no further inquiry'}
    entry = loaded['_plans'][_state_key(remaining)]
    state = RESOLVED if entry['resolved'] else OPEN
    db.execute('UPDATE archive_ticket SET state=?, remaining=?, spent=? WHERE ticket=?',
               (state, encode(sorted(remaining)), spent, ticket))
    row = _fetch(db, ticket)
    result = _readback(db, row, db.execute('SELECT * FROM archive_acceptance WHERE ticket=? AND seq=?',
                                           (ticket, seq)).fetchone())
    result.update(_summary(_load(row)))
    if state == OPEN:
        result['next'] = _option_json(_policy_choice(_load(row)))
    return _json_safe(result)


def correct_ticket(db, data):
    """晚到的认单更正：排除几种情形，其余批数仍按原账。"""
    ticket = identifier(data['ticket'], 'ticket')
    at = integer(data['at'], 'at')
    row = _fetch(db, ticket)
    if row['state'] == AWAITING:
        raise ServiceError(409, 'inquiry_open', 'Answer the outstanding inquiry before a correction')
    if row['state'] in (RESOLVED, HALTED):
        raise ServiceError(409, 'ticket_closed', 'A closed ticket cannot be corrected')
    exclude_raw = data.get('exclude_scenarios', [])
    if not isinstance(exclude_raw, list):
        raise ValueError('exclude_scenarios must be an array')
    exclude = {identifier(str(item), 'scenario') for item in exclude_raw}
    loaded = _load(row)
    known = {item['id'] for item in loaded['scenarios']}
    unknown = exclude - known
    if unknown:
        raise ValueError(f'unknown scenario: {sorted(unknown)[0]}')
    remaining = loaded['_remaining'] - exclude
    if not remaining:
        state = HALTED
        db.execute('UPDATE archive_ticket SET state=?, remaining=? WHERE ticket=?',
                   (state, encode([]), ticket))
        return {'ticket': ticket, 'state': HALTED, 'at': at,
                'note': 'correction removes every remaining record; no further inquiry'}
    entry = loaded['_plans'][_state_key(remaining)]
    state = RESOLVED if entry['resolved'] else OPEN
    db.execute('UPDATE archive_ticket SET state=?, remaining=? WHERE ticket=?',
               (state, encode(sorted(remaining)), ticket))
    row = _fetch(db, ticket)
    result = {'ticket': ticket, 'state': state, 'at': at, **_summary(_load(row))}
    if state == OPEN:
        result['next'] = _option_json(_policy_choice(_load(row)))
    return _json_safe(result)


def _readback(db, row, acceptance):
    """凭接件号回读：当时问的联号、收的费用和向老板承诺的最贵一批费用。"""
    return {'ticket': row['ticket'], 'seq': acceptance['seq'],
            'question': acceptance['question'], 'copies': json.loads(acceptance['copies']),
            'fee': acceptance['fee'], 'cap': acceptance['cap'],
            'accepted_at': acceptance['accepted_at'], 'answer': acceptance['answer'],
            'answered_at': acceptance['answered_at']}


def read_ticket(db, data):
    ticket = identifier(data['ticket'], 'ticket')
    row = _fetch(db, ticket)
    loaded = _load(row)
    acceptances = [dict(item) for item in db.execute(
        'SELECT seq,question,copies,fee,cap,accepted_at,answer,answered_at '
        'FROM archive_acceptance WHERE ticket=? ORDER BY seq', (ticket,))]
    for item in acceptances:
        item['copies'] = json.loads(item['copies'])
    result = {'ticket': ticket, **_summary(loaded),
              'boss_cap': loaded['_boss_cap'], 'accountant_cap': loaded['_accountant_cap'],
              'chosen_policy': loaded['_chosen'], 'acceptances': acceptances}
    if row['state'] == OPEN:
        result['next'] = _option_json(_policy_choice(loaded))
    return _json_safe(result)
