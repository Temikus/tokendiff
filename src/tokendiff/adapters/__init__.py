from tokendiff.adapters.base import Adapter
from tokendiff.adapters.claude_code import ClaudeCode
from tokendiff.adapters.codex import Codex
from tokendiff.adapters.opencode import OpenCode
from tokendiff.adapters.pi import Pi

ADAPTERS: dict[str, Adapter] = {a.name: a for a in (ClaudeCode(), Pi(), OpenCode(), Codex())}
