# The original T-Reqs example grammar, in T-Reqs' own config format.
#
# Kept verbatim so Chimera can be run against the published baseline and the
# two compared directly -- "we found N more than T-Reqs" is only a claim if the
# same grammar runs through both. Chimera's loader executes this file and reads
# the `config` attributes back, so the format needs no translation.
#
# Note what it does NOT do: there is no body structure here at all (`<the-body>`
# is ten literal B's), so it cannot exercise a body parser. That gap is the
# reason Chimera's own packs exist.

config.grammar = {
    '<start>': ['<request>'],
    '<request>': [
        '(<request-line><base><the-body>, opt(prob=0.9))',
        '<request-line><newline>',
    ],
    '<request-line>': [
        '<method-name><space><uri><space><protocol><separator><version><newline>'
    ],
    '<method-name>': [
        '(GET, opt(prob=0.99))',
        'HEAD', 'POST', 'PUT', 'DELETE', 'CONNECT', 'OPTIONS', 'TRACE', 'PATCH',
    ],
    '<uri>': ['/_URI_'],
    '<protocol>': ['HTTP'],
    '<separator>': ['/'],
    '<version>': ['0.9', '1.0', '1.1'],
    '<space>': [' '],
    '<newline>': ['\r\n'],
    '<base>': [
        'Host: _HOST_\r\n'
        'Connection:close\r\n'
        'X-Request-ID: _REQUEST_ID_\r\n'
        'Content-Length: _CONTENT_LENGTH_\r\n'
        '\r\n'
    ],
    '<the-body>': ['BBBBBBBBBB'],
}

# 0 = tree mutation, 1 = string mutation (T-Reqs' encoding; Chimera maps these
# onto MutationKind.TREE / MutationKind.STRING on load).
config.symbol_mutation_types = {
    '<request-line>': 0,
    '<method-name>': 1,
    '<space>': 1,
    '<protocol>': 1,
    '<separator>': 1,
    '<version>': 1,
    '<newline>': 1,
}

config.symbol_pool = [
    '(<request-line>, opt(prob=0.9))',
    '<method-name>', '<space>', '<protocol>', '<separator>', '<version>', '<newline>',
]

config.char_pool = [chr(i) for i in range(0x00, 0x80)]

config.min_num_mutations = 1
config.max_num_mutations = 1

# Unused by Chimera (witnesses come from witnesses/witnesses.yaml) but kept so the
# file still loads in stock T-Reqs.
config.target_urls = [f'http://localhost:{10001 + i}/' for i in range(8)]
config.target_host_headers = ['localhost'] * 8
