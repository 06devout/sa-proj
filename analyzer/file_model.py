"""Explicit ASCII file fixtures and isolated, per-path file states. No host IO during analysis."""
import ast
from dataclasses import dataclass, replace
import z3
from .strings import literal

STATE = '__semdiff_file_state__'


def validate(files):
    if files is None:
        return
    if not isinstance(files, dict):
        raise ValueError('File fixtures must be a dictionary of basename -> ASCII contents or None')
    if len({name.casefold() for name in files if isinstance(name, str)}) != len(files):
        raise ValueError('File fixture basenames must not collide ignoring case')
    for name, contents in files.items():
        if (not isinstance(name, str) or not name or name in ('.', '..') or '/' in name or '\\' in name
                or '\x00' in name or not name.isascii() or (contents is not None and (not isinstance(contents, str) or not contents.isascii()))):
            raise ValueError('File fixtures require ASCII basenames and ASCII contents or None')


@dataclass(frozen=True)
class FileHandle:
    identifier: int
    name: str
    mode: str


@dataclass(frozen=True)
class FileState:
    contents: dict
    positions: dict
    owners: dict
    closed: frozenset = frozenset()


def initial(files):
    return FileState({k: literal(v) for k, v in files.items() if v is not None}, {}, {})


def filename(executor, node):
    if executor.program.files is None:
        executor.reject(node, 'file operations require an explicit initial file environment')
    if len(executor.call_stack) != 1:
        executor.reject(node, 'file operations inside helpers are unsupported')
    if not isinstance(node, ast.Constant) or not isinstance(node.value, str) or node.value not in executor.program.files:
        executor.reject(node, 'file path must be a literal basename declared in the file environment')
    return node.value


def exists_node(node):
    return (isinstance(node, ast.Attribute) and node.attr == 'exists' and isinstance(node.value, ast.Attribute)
            and node.value.attr == 'path' and isinstance(node.value.value, ast.Name) and node.value.value.id == 'os')


def exists(executor, node, env):
    if not executor.program.os_imported or len(node.args) != 1:
        executor.reject(node, 'only imported os.path.exists with one declared path is supported')
    name = filename(executor, node.args[0])
    return z3.BoolVal(name in env[STATE].contents)


def open_file(executor, node, env, path):
    if len(node.args) != 2 or not isinstance(node.args[1], ast.Constant) or node.args[1].value not in ('r', 'w'):
        executor.reject(node, 'open requires a declared path and literal r/w mode')
    name = filename(executor, node.args[0])
    mode = node.args[1].value
    state = env[STATE]
    if any(owner == name and identifier not in state.closed for identifier, owner in state.owners.items()):
        executor.reject(node, 'multiple simultaneously open handles to one file are unsupported')
    contents = dict(state.contents)
    if mode == 'r':
        executor.pending_errors.append((z3.And(path, name not in contents), 'FileNotFoundError'))
        text = z3.simplify(contents.get(name, literal('')))
        if not z3.is_string_value(text):
            executor.reject(node, 'reading a symbolic write is unsupported')
        contents[name] = literal(text.as_string().replace('\r\n', '\n').replace('\r', '\n'))
    else:
        contents[name] = literal('')
    identifier = len(state.positions)
    positions = {**state.positions, identifier: z3.IntVal(0)}
    env[STATE] = replace(state, contents=contents, positions=positions, owners={**state.owners, identifier: name})
    return FileHandle(identifier, name, mode)


def method(executor, node, env, path, handle):
    state = env[STATE]
    target = node.func.attr
    if target == 'close' and not node.args:
        env[STATE] = replace(state, closed=state.closed | {handle.identifier})
        return None
    executor.pending_errors.append((z3.And(path, handle.identifier in state.closed), 'ValueError'))
    if target == 'readline' and not node.args and handle.mode == 'r':
        text = state.contents.get(handle.name, literal(''))
        position = state.positions[handle.identifier]
        newline = z3.IndexOf(text, literal('\n'), position)
        end = z3.If(newline >= 0, newline + 1, z3.Length(text))
        result = z3.SubString(text, position, end - position)
        env[STATE] = replace(state, positions={**state.positions, handle.identifier: end})
        return result
    if target == 'write' and len(node.args) == 1 and handle.mode == 'w':
        text = executor.expression(node.args[0], env, path)
        if not isinstance(text, z3.SeqRef) or text.sort() != z3.StringSort():
            executor.reject(node, 'write requires an ASCII string')
        # A write replaces from the handle position, preserving the rest of the file.
        state = env[STATE]
        old = state.contents.get(handle.name, literal(''))
        position = state.positions[handle.identifier]
        end = position + z3.Length(text)
        updated = z3.Concat(z3.SubString(old, 0, position), text,
                            z3.SubString(old, end, z3.Length(old) - end))
        env[STATE] = replace(state, contents={**state.contents, handle.name: updated},
                             positions={**state.positions, handle.identifier: end})
        return z3.Length(text)
    executor.reject(node, 'unsupported file method, arguments or mode')
