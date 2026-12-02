"""Bounded read-only MySQL diagnostics; no arbitrary SQL or remote access."""
from urllib.parse import urlparse,unquote
import os
import re
import shutil
import development_mysql as mysql


def database(root,url,action,schema,table,columns,limit,managed):
    import lead_workspace_ops as ops
    allow_fixture=os.environ.get('GASTON_DATABASE_ALLOW_FIXTURE_DATA')=='1'
    if action=='status':
        return ops.response('ready',engine='mysql',mysql_installed=bool(shutil.which('mysql')),
            docker_cli_installed=bool(shutil.which('docker')),readonly_url_configured=bool(url),
            fixture_data_enabled=allow_fixture,managed_development_status=(managed or {}).get('status'),
            note='Use connectivity to verify a local MySQL read-only connection.')
    if action not in ops.DB_ACTIONS or not url:
        return ops.response('blocked',reason='An authorized local MySQL read-only role is required')
    try:
        parsed=urlparse(url)
        if (parsed.scheme!='mysql' or parsed.hostname not in ('127.0.0.1','localhost','::1') or
                parsed.query or parsed.fragment or parsed.params):
            raise ValueError('Invalid local MySQL connection')
        host='::1' if parsed.hostname=='::1' else '127.0.0.1'
        port=3306 if parsed.port is None else parsed.port
        user=unquote(parsed.username or '')
        password=unquote(parsed.password or '')
        db=unquote(parsed.path[1:]) if parsed.path.startswith('/') else ''
        ident=lambda v:isinstance(v,str) and bool(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}',v))
        if not ident(db) or not ident(user) or not 1<=port<=65535 or '\0' in password:
            raise ValueError('Invalid local MySQL connection')
        # The MCP's historical default is public (PostgreSQL). MySQL uses its
        # configured database as schema; do not inspect other databases.
        if schema=='public':schema=db
        if schema!=db or (table!='' and not ident(table)):raise ValueError('Invalid database or table')
        if action in ('columns','constraints','indexes','table_stats')+ops.DB_FIXTURE_ACTIONS and not table:
            raise ValueError('Choose an exact table')
        if type(limit) is not int or not 1<=limit<=50:raise ValueError('Invalid row limit')
        columns=[] if columns is None else columns
        if not isinstance(columns,list) or len(columns)>8 or any(not ident(c) for c in columns) or len(set(columns))!=len(columns):
            raise ValueError('Invalid column list')
        if bool(columns)!=(action in ('sample','duplicates')):raise ValueError('Explicit columns required only for sample/duplicates')
        if action in ops.DB_FIXTURE_ACTIONS and not allow_fixture:
            return ops.response('blocked',reason='Synthetic fixture data diagnostics require separate developer opt-in')
        if action=='sample' and any(re.search(r'password|passwd|secret|token|api_?key|private_?key|credential|authorization',c,re.I) for c in columns):
            raise ValueError('Credential-like columns cannot be sampled')
    except (ValueError,TypeError,UnicodeError):
        return ops.response('blocked',reason='Invalid MySQL diagnostic parameters; only simple identifiers and loopback connections are supported')
    if not shutil.which('mysql'):return ops.response('blocked',reason='MySQL client is missing')
    quote=lambda v:chr(96)+v+chr(96)
    qualified=quote(db)+'.'+quote(table)
    condition=f"TABLE_SCHEMA='{db}' AND TABLE_NAME='{table}'"
    group=', '.join(quote(c) for c in columns)
    sample=', '.join(f"'{c}', LEFT(CAST({quote(c)} AS CHAR),160)" for c in columns)
    queries={
        'connectivity':('SELECT DATABASE(),CURRENT_USER(),@@session.transaction_read_only;',['database','user','transaction_read_only']),
        'tables':(f"SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='{db}' AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME LIMIT 100;",['table_name']),
        'columns':(f'SELECT COLUMN_NAME,DATA_TYPE,IS_NULLABLE FROM information_schema.COLUMNS WHERE {condition} ORDER BY ORDINAL_POSITION LIMIT 150;',['column_name','data_type','is_nullable']),
        'migrations':(f"SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='{db}' AND (TABLE_NAME LIKE '%flyway%' OR TABLE_NAME LIKE '%changelog%' OR TABLE_NAME LIKE '%migration%') ORDER BY TABLE_NAME LIMIT 30;",['table_name']),
        'constraints':(f'SELECT CONSTRAINT_NAME,CONSTRAINT_TYPE FROM information_schema.TABLE_CONSTRAINTS WHERE {condition} ORDER BY CONSTRAINT_NAME LIMIT 100;',['name','type']),
        'indexes':(f'SELECT INDEX_NAME,COLUMN_NAME,NON_UNIQUE FROM information_schema.STATISTICS WHERE {condition} ORDER BY INDEX_NAME,SEQ_IN_INDEX LIMIT 100;',['name','column','non_unique']),
        'table_stats':(f'SELECT TABLE_ROWS,DATA_LENGTH,INDEX_LENGTH FROM information_schema.TABLES WHERE {condition};',['estimated_rows','data_bytes','index_bytes']),
        'count':(f'SELECT COUNT(*) FROM {qualified};',['visible_rows']),
        'duplicates':(f'SELECT COUNT(*),COALESCE(SUM(n-1),0) FROM (SELECT COUNT(*) AS n FROM {qualified} GROUP BY {group} HAVING COUNT(*)>1) AS duplicate_sets;',['duplicate_groups','extra_rows']),
        'sample':(f'SELECT JSON_OBJECT({sample}) FROM {qualified} LIMIT {limit};',columns),
    }
    def query(sql):
        return mysql.host_query(port,user,password,
            'SET SESSION max_execution_time=3000; SET SESSION TRANSACTION READ ONLY; START TRANSACTION READ ONLY; '+sql+' ROLLBACK;',
            database=db,host=host)
    try:
        if action in ops.DB_FIXTURE_ACTIONS:
            guard=query(f"SELECT COUNT(*) FROM information_schema.TABLES WHERE {condition} AND TABLE_TYPE='BASE TABLE' AND ENGINE='InnoDB';")
            if not guard or guard.returncode or guard.stdout.strip()!='1':
                return ops.response('blocked',reason='Fixture data diagnostics require an ordinary local InnoDB table')
        sql,fields=queries[action]
        result=query(sql)
        if not result or result.returncode:
            return ops.response('blocked',reason='MySQL read-only diagnostic failed; check local connection, role and timeout')
        if action=='connectivity' and result.stdout.strip().rsplit('\t',1)[-1]!='1':
            return ops.response('blocked',reason='MySQL read-only transaction mode could not be confirmed')
        safe=ops._scrub(result.stdout,limit=None)
        return ops.response('ready',engine='mysql',action=action,rows=safe[:ops.MAX_OUTPUT],
            row_count=len(result.stdout.splitlines()),output_truncated=len(safe)>ops.MAX_OUTPUT,
            read_only=True,fields=fields,note='Diagnostic evidence, not an acceptance test. Table statistics are estimates.')
    except (ValueError,OSError,TypeError):
        return ops.response('blocked',reason='Local MySQL diagnostic unavailable')
