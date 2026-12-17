"""Project-level paths. Config and data stay at the repository root, whatever the package layout."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(ROOT, ".env")
PERSONA_PATH = os.path.join(ROOT, "persona.json")
OAUTH_TOKEN_PATH = os.path.join(ROOT, ".ha_mcp_oauth.json")
MODELS_DIR = os.path.join(ROOT, "models")
HA_CACHE_PATH = os.path.join(ROOT, ".ha_cache.json")         # HA 도구/기기 목록 캐시
HA_ALIASES_PATH = os.path.join(ROOT, "ha_aliases.json")   # 기기/구역의 한국어 별칭 (직접 편집)
DEVICE_SETTINGS_PATH = os.path.join(ROOT, "device_settings.json")   # 관리 권한, Echo 소리 크기
LOCATIONS_PATH = os.path.join(ROOT, "locations.json")     # 기기별 위치 (설정 화면에서 입력)
