"""말한 기기/구역 이름을 Home Assistant 에 등록된 이름으로 맞춘다.

HA 의 인텐트 도구는 이름이 정확히 같아야 동작하는데, 한국어로 명령하면 모델이 "거실 스탠드"처럼
번역된 이름을 넘기기 쉽다. 별칭은 저장소 루트의 ha_aliases.json 에서 고칠 수 있다.
"""
import json
import re

from common.paths import HA_ALIASES_PATH

DEFAULT_AREAS = {
    "거실": "Living room", "침실": "bedroom", "안방": "bedroom",
    "주방": "Kitchen", "부엌": "Kitchen",
}


def _key(text):
    return re.sub(r"[\s_\-']+", "", str(text)).casefold()


def parse_inventory(context):
    """컨텍스트 스냅샷에서 [(이름, 구역, 도메인)] 을 뽑는다. 'A, B' 는 한 기기의 여러 이름이다."""
    entries = []
    for block in re.split(r"(?m)^- names: ", context or "")[1:]:
        names = block.split("\n", 1)[0].strip().strip("'\"")
        area = re.search(r"(?m)^\s+areas: (.+)$", block)
        domain = re.search(r"(?m)^\s+domain: (.+)$", block)
        for name in names.split(", "):
            entries.append((name, area.group(1).strip() if area else "",
                            domain.group(1).strip() if domain else ""))
    return entries


def load_aliases(path=HA_ALIASES_PATH):
    """(이름 별칭 {HA 이름: [별칭]}, 구역 별칭 {별칭: HA 구역}). 파일이 없거나 깨지면 기본값."""
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        names = {str(k): [str(a) for a in v] for k, v in data.get("names", {}).items()
                 if isinstance(v, list)}
        areas = {**DEFAULT_AREAS, **{str(k): str(v) for k, v in data.get("areas", {}).items()}}
    except (OSError, ValueError, AttributeError):
        return {}, dict(DEFAULT_AREAS)
    return names, areas


def resolve_arguments(arguments, context, path=HA_ALIASES_PATH):
    """도구 인자의 name/area 를 등록된 이름으로 바꾼 사본. 모르는 이름은 그대로 둔다."""
    entries = parse_inventory(context)
    aliases, areas = load_aliases(path)
    resolved = dict(arguments)

    area = resolved.get("area")
    if isinstance(area, str) and area:
        known = {_key(a): a for _n, a, _d in entries if a}
        translated = {_key(k): v for k, v in areas.items()}.get(_key(area), area)
        resolved["area"] = known.get(_key(translated), translated)

    name = resolved.get("name")
    if isinstance(name, str) and name:
        known = {_key(n): n for n, _a, _d in entries}
        if _key(name) not in known:
            for target, spoken in aliases.items():
                if _key(name) in map(_key, spoken):
                    name = target
                    break
        resolved["name"] = known.get(_key(name), name)
    return resolved


def failure_hint(arguments, context):
    """실패한 호출에 덧붙일 재시도 정보: 등록된 이름 목록 (도메인/구역이 맞는 것 우선)."""
    entries = parse_inventory(context)
    domains = arguments.get("domain") or []
    domains = [domains] if isinstance(domains, str) else list(domains)
    if domains:
        entries = [e for e in entries if e[2] in domains] or entries
    area = _key(arguments.get("area") or "")
    if area:
        entries = [e for e in entries if _key(e[1]) == area] or entries
    return {
        "valid_names": list(dict.fromkeys(n for n, _a, _d in entries)),
        "hint": "If the name did not match, retry once with the closest entry of "
                "valid_names copied exactly. Do not translate it.",
    }


def instruction(context, path=HA_ALIASES_PATH):
    """시스템 지시에 넣을 이름 사용 규칙과 별칭 표."""
    known = {n for n, _a, _d in parse_inventory(context)}
    aliases, areas = load_aliases(path)
    table = "; ".join(
        f"{'/'.join(spoken)} = {target}"
        for target, spoken in aliases.items() if target in known and spoken)
    text = (
        "\nHome Assistant naming rule: in tool arguments, 'name' and 'area' must be "
        "copied exactly as written in the inventory, whatever language the user "
        "speaks. Never translate or romanize them. Match Korean requests to the "
        "inventory entry by meaning. Areas: "
        + ", ".join(f"{k} = {v}" for k, v in areas.items())
        + ". If a tool call fails because a name did not match, retry once with a "
        "name from valid_names before reporting the failure.")
    if table:
        text += " Korean names for devices: " + table + "."
    return text
