"""Streaming reader for ASCII (keyvalues2) DMX element graphs; values stay raw strings."""
import re

_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[{}\[\],]')
_ESC = re.compile(r'\\([\\"nrt])')
_ESCAPE = {'\\': '\\', '"': '"', 'n': '\n', 'r': '\r', 't': '\t'}


class DMXError(ValueError):
    pass


class Element:
    __slots__ = ('type', 'attrs', 'types')

    def __init__(self, type_name):
        self.type = type_name
        self.attrs = {}
        self.types = {}

    def get(self, key, default=None):
        return self.attrs.get(key, default)

    def __getitem__(self, key):
        return self.attrs[key]


class Document:
    def __init__(self, root, elements):
        self.root = root
        self.elements = elements

    def resolve(self, value):
        """Resolve an element or a UUID reference; missing references yield None."""
        return value if isinstance(value, Element) else self.elements.get(value)


class _Reader:
    def __init__(self, file):
        self.file = file
        self.tokens = self._tokens()
        self.elements = {}

    def _tokens(self):
        pending = ''
        first_line = 2
        for line_no, line in enumerate(self.file, 2):
            if pending:
                line = pending + line
            else:
                first_line = line_no
            pos = 0
            for match in _TOKEN.finditer(line):
                # A partial quoted string must be completed before scanning on.
                gap = line[pos:match.start()]
                if '"' in gap:
                    break
                raw = match.group()
                if raw[0] == '"':
                    value = raw[1:-1]
                    if '\\' in value:
                        value = _ESC.sub(lambda m: _ESCAPE[m.group(1)], value)
                    yield value, True, first_line
                else:
                    yield raw, False, first_line
                pos = match.end()
            tail = line[pos:]
            pending = tail[tail.index('"'):] if '"' in tail else ''
        if pending:
            raise DMXError('Unterminated quoted string at line %d' % first_line)

    def next(self):
        try:
            return next(self.tokens)
        except StopIteration:
            raise DMXError('Unexpected end of DMX file') from None

    def expect(self, value):
        token, quoted, line = self.next()
        if quoted or token != value:
            raise DMXError('Expected %s at line %d' % (value, line))

    def element(self, type_name):
        self.expect('{')
        result = Element(type_name)
        while True:
            name, quoted, line = self.next()
            if not quoted and name == '}':
                break
            if not quoted:
                raise DMXError('Expected attribute name at line %d' % line)
            kind, quoted, line = self.next()
            if not quoted:
                raise DMXError('Expected attribute type at line %d' % line)
            if kind.endswith('_array'):
                self.expect('[')
                value = []
                while True:
                    item, is_quoted, item_line = self.next()
                    if not is_quoted:
                        if item == ']':
                            break
                        if item == ',':
                            continue
                        raise DMXError('Unexpected token in array at line %d' % item_line)
                    if kind == 'element_array':
                        if item == 'element':
                            item, q, item_line = self.next()
                            if not q:
                                raise DMXError('Expected element reference at line %d' % item_line)
                        else:
                            item = self.element(item)
                    value.append(item)
            elif kind not in ('element', 'elementid') and kind.startswith('Dm'):
                value = self.element(kind)
            else:
                value, quoted, line = self.next()
                if not quoted:
                    raise DMXError('Expected attribute value at line %d' % line)
            result.attrs[name] = value
            result.types[name] = kind
        id_value = result.get('id')
        if id_value:
            self.elements[id_value] = result
        return result


def load(path):
    """Read an ASCII DMX file and return a Document with root and UUID index."""
    with open(path, 'r', encoding='utf-8-sig', errors='strict') as file:
        header = file.readline()
        if not re.search(r'dmx\s+encoding\s+keyvalues2\s+\d+', header, re.I):
            raise DMXError('Expected an ASCII keyvalues2 DMX header')
        reader = _Reader(file)
        type_name, quoted, line = reader.next()
        if not quoted:
            raise DMXError('Expected root element type at line %d' % line)
        root = reader.element(type_name)
        # keyvalues2 commonly stores additional definitions after the root.
        for type_name, quoted, line in reader.tokens:
            if not quoted:
                raise DMXError('Expected element type at line %d' % line)
            reader.element(type_name)
        return Document(root, reader.elements)

