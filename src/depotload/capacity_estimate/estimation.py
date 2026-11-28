from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .contracts import CapacityDecision, ChargeSample, PackSwap

CENT = Decimal(".01")
MIN_RISE_PCT = 10
CONFIRMATIONS_REQUIRED = 2


def _minute(value, field):
    if type(value) is not int or not 0 <= value <= 3000:
        raise ValueError(f"充电样本{field}应为营运日分钟")
    return value


def parse_samples(raw) -> tuple[ChargeSample, ...]:
    samples = []
    for row in raw:
        try:
            coach = str(row["coach"]).strip()
            duty = str(row["duty"]).strip()
            bay = str(row["bay"]).strip()
            start = _minute(row["start"], "开始")
            ending = _minute(row["ending"], "结束")
            booked = _minute(row["booked"], "入账")
            delivered = Decimal(str(row["delivered_kwh"]))
            verified = row["verified"]
            before = row["soc_before"]
            after = row["soc_after"]
        except KeyError as error:
            raise ValueError("充电样本缺少必填字段") from error
        except InvalidOperation as error:
            raise ValueError("充电样本实收电量不是有效数值") from error
        if not coach or not duty or not bay:
            raise ValueError("充电样本车辆、车次与枪位必填")
        if not delivered.is_finite() or not 0 < delivered <= 650:
            raise ValueError("充电样本实收电量超出工程范围")
        if ending <= start:
            raise ValueError("充电样本结束分钟须晚于开始")
        if isinstance(before, bool) or isinstance(after, bool):
            raise ValueError("充电样本电量百分比非法")
        try:
            before = float(before)
            after = float(after)
        except (TypeError, ValueError) as error:
            raise ValueError("充电样本电量百分比非法") from error
        if not 0 <= before < after <= 100:
            raise ValueError("充电样本充电前后电量百分比越界")
        if type(verified) is not bool:
            raise ValueError("充电样本验签字段应为布尔值")
        samples.append(ChargeSample(coach, duty, bay, start, ending, delivered,
                                    before, after, verified, booked))
    return tuple(samples)


def parse_swaps(raw) -> tuple[PackSwap, ...]:
    swaps = []
    for row in raw:
        try:
            coach = str(row["coach"]).strip()
            at = _minute(row["at"], "换包")
        except KeyError as error:
            raise ValueError("换包记录缺少必填字段") from error
        if not coach:
            raise ValueError("换包记录车辆必填")
        swaps.append(PackSwap(coach, at))
    return tuple(swaps)


def qualified(samples, swaps, now, min_rise=MIN_RISE_PCT) -> tuple[ChargeSample, ...]:
    if type(now) is not int or now < 0:
        raise ValueError("容量估算时点应为营运日分钟")
    swapped = {}
    for swap in swaps:
        swapped[swap.coach] = max(swapped.get(swap.coach, 0), swap.at)
    sessions = {}
    for sample in samples:
        if not sample.verified or sample.booked > now:
            continue
        if sample.start < swapped.get(sample.coach, 0):
            continue
        if sample.rise_pct < min_rise:
            continue
        sessions.setdefault((sample.coach, sample.bay, sample.start), []).append(sample)
    admitted = []
    for key in sorted(sessions):
        group = sessions[key]
        if len({item.implied_capacity() for item in group}) > 1:
            continue
        admitted.append(group[0])
    return tuple(admitted)


def decide(coach, nameplate_kwh, samples) -> CapacityDecision:
    nameplate = Decimal(str(nameplate_kwh))
    if not nameplate.is_finite() or nameplate <= 0:
        raise ValueError("车辆铭牌容量非法")
    estimates = tuple(sorted(item.implied_capacity() for item in samples))
    spread = estimates[-1] - estimates[0] if estimates else Decimal(0)
    confirmations = sum(estimate < nameplate for estimate in estimates)
    if len(estimates) >= 2 and spread > nameplate / 10:
        return CapacityDecision(coach, nameplate, nameplate, "人工点验",
                                len(estimates), confirmations, spread, estimates)
    if confirmations >= CONFIRMATIONS_REQUIRED:
        mean = (sum(estimates) / len(estimates)).quantize(CENT, rounding=ROUND_HALF_UP)
        return CapacityDecision(coach, nameplate, mean, "估算容量",
                                len(estimates), confirmations, spread, estimates)
    return CapacityDecision(coach, nameplate, nameplate, "铭牌容量",
                            len(estimates), confirmations, spread, estimates)


def assess(fleet, samples, swaps, now) -> dict[str, CapacityDecision]:
    coaches = {}
    for vehicle in fleet:
        coaches.setdefault(vehicle.coach, vehicle.battery_kwh)
    admitted = qualified(samples, swaps, now)
    by_coach = {}
    for sample in admitted:
        by_coach.setdefault(sample.coach, []).append(sample)
    return {coach: decide(coach, nameplate, tuple(by_coach.get(coach, ())))
            for coach, nameplate in sorted(coaches.items())}
