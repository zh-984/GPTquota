"""Read-only app for Codex. All data and HTML are delivered over the local MCP pipe."""
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ledger import Dashboard, VERSION

URI = 'ui://token-lens/usage.html'
MIME = 'text/html;profile=mcp-app'
PANEL = (HERE / 'panel.html').read_text(encoding='utf-8')
_args = sys.argv[1:]
_codex_exe = _args[_args.index('--codex') + 1] if '--codex' in _args and _args.index('--codex') + 1 < len(_args) else None
METER = Dashboard(online='--truesota' in _args, codex_exe=_codex_exe)
RESOURCE = {'uri': URI, 'name': 'Token Lens', 'mimeType': MIME}
INFO = {'name': 'token-lens', 'version': VERSION, 'title': 'Token Lens'}
OPTIONS = {'type': 'object', 'properties': {'chat': {'type': 'string', 'maxLength': 16},
           'source': {'type':'string','enum':['auto','local','api','api_local','cc','account']},
           'force': {'type': 'boolean'}}, 'additionalProperties': False}
UPDATE_OPTIONS = {'type': 'object', 'properties': {'action': {'type': 'string', 'enum': ['check', 'dismiss', 'apply']}},
                  'required': ['action'], 'additionalProperties': False}
READ_ONLY = {'readOnlyHint': True, 'destructiveHint': False, 'openWorldHint': False, 'idempotentHint': True}
UPDATE_HINTS = {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': True, 'idempotentHint': False}
TOOLS = [dict(name='usage_panel', title='Token Lens', description='本机 Token 用量与美元估值',
              inputSchema=OPTIONS, annotations=READ_ONLY,
              _meta={'ui': {'resourceUri': URI, 'visibility': ['app']},
                     'openai/ui': {'entrypoints': [{'type': 'global'}, {'type': 'thread'}]}}),
         dict(name='usage_refresh', title='刷新用量', description='更新本机用量汇总',
              inputSchema=OPTIONS, annotations=READ_ONLY, _meta={'ui': {'visibility': ['app']}}),
         dict(name='update_action', title='检查或更新插件', description='检查、暂缓或安装 Token Lens 官方新版本',
              inputSchema=UPDATE_OPTIONS, annotations=UPDATE_HINTS, _meta={'ui': {'visibility': ['app']}})]


def dispatch(method, params):
    if method in ('initialize', 'server/discover'):
        return dict(protocolVersion=params.get('protocolVersion','2025-11-25'), serverInfo=INFO,
                    capabilities={'tools': {}, 'resources': {}, 'extensions': {'io.modelcontextprotocol/ui': {}}})
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': TOOLS}
    if method == 'resources/list':
        return {'resources': [RESOURCE]}
    if method == 'resources/templates/list':
        return {'resourceTemplates': []}
    if method == 'resources/read' and params.get('uri') == URI:
        return {'contents': [dict(uri=URI, mimeType=MIME, text=PANEL, _meta={
            'ui': {'prefersBorder': False, 'csp': {'connectDomains': [], 'resourceDomains': []}}})]}
    if method == 'tools/call' and params.get('name') in ('usage_panel', 'usage_refresh'):
        args = params.get('arguments') or {}
        data = METER.snapshot(args.get('chat', ''), args.get('source','auto'), bool(args.get('force', False)))
        return {'content': [], 'structuredContent': data}
    if method == 'tools/call' and params.get('name') == 'update_action':
        args = params.get('arguments') or {}
        return {'content': [], 'structuredContent': METER.updater.handle(args.get('action', ''))}
    raise LookupError


def serve():
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line)
            if not isinstance(message, dict) or 'id' not in message:
                continue
        except ValueError:
            continue
        resp = dict(jsonrpc='2.0', id=message['id'])
        try:
            resp['result'] = dispatch(message.get('method'), message.get('params') or {})
        except LookupError:
            resp['error'] = {'code': -32601, 'message': 'Unknown method or resource'}
        except Exception:
            resp['error'] = {'code': -32603, 'message': 'Local statistics unavailable'}
        print(json.dumps(resp, ensure_ascii=False, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    serve()
