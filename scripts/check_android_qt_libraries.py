"""Check the compiled Qt preload arrays against release-installable APK files.

Android's release installer extracts lib/<abi>/lib*.so, not every .so in that
directory. A valid ELF can therefore be packaged and still be absent from
nativeLibraryDir when QtLoader requests it. Inspect the actual resource arrays,
not arbitrary string-pool text, and do not extract archive paths to disk.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import struct
import zipfile


LIBRARY_ARRAYS = ('qt_libs', 'load_local_libs', 'bundled_libs')
MAX_RESOURCE_BYTES = 16 * 1024 * 1024


class LibraryCheckError(ValueError):
    pass


def _u16(data, offset):
    return struct.unpack_from('<H', data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from('<I', data, offset)[0]


def _chunks(data, start, stop):
    while start < stop:
        if start + 8 > stop:
            raise LibraryCheckError('Truncated Android resource chunk')
        kind, header, size = struct.unpack_from('<HHI', data, start)
        if header < 8 or size < header or start + size > stop:
            raise LibraryCheckError('Invalid Android resource chunk bounds')
        yield kind, header, data[start:start+size]
        start += size


def _string_pool(data):
    if len(data) < 28:
        raise LibraryCheckError('Truncated Android string pool')
    kind, header, size = struct.unpack_from('<HHI', data)
    count, styles, flags, start, style_start = struct.unpack_from('<5I', data, 8)
    stop = style_start or size
    if (kind != 1 or header < 28 or size != len(data) or count > 100000
            or styles > count or start < header + (count+styles)*4
            or not start <= stop <= size):
        raise LibraryCheckError('Invalid Android string pool bounds')
    utf8 = bool(flags & 0x100)

    def length(position):
        width, mask = (1, 0x80) if utf8 else (2, 0x8000)
        if position + width > stop:
            raise LibraryCheckError('Truncated Android string length')
        first = data[position] if utf8 else _u16(data, position)
        position += width
        if first & mask:
            if position + width > stop:
                raise LibraryCheckError('Truncated extended Android string length')
            second = data[position] if utf8 else _u16(data, position)
            first = ((first & ~mask) << (8 if utf8 else 16)) | second
            position += width
        return first, position

    strings = []
    for index in range(count):
        position = start + _u32(data, header + index*4)
        if not start <= position < stop:
            raise LibraryCheckError('Android string offset is outside its data')
        count_chars, position = length(position)
        if utf8:
            count_chars, position = length(position)
        byte_count = count_chars * (1 if utf8 else 2)
        end, terminator = position + byte_count, 1 if utf8 else 2
        if end + terminator > stop or data[end:end+terminator] != bytes(terminator):
            raise LibraryCheckError('Truncated or unterminated Android resource string')
        strings.append(data[position:end].decode('utf-8' if utf8 else 'utf-16le'))
    return strings


def compiled_library_arrays(data):
    """Read named string-array values from a bounded binary resources.arsc."""
    try:
        if len(data) > MAX_RESOURCE_BYTES or len(data) < 12:
            raise LibraryCheckError('resources.arsc is missing or too large')
        kind, header, size = struct.unpack_from('<HHI', data)
        if kind != 2 or header < 12 or size != len(data):
            raise LibraryCheckError('Expected a compiled Android resource table')
        chunks = list(_chunks(data, header, size))
        pools = [chunk for kind, _, chunk in chunks if kind == 1]
        if len(pools) != 1:
            raise LibraryCheckError('Expected one global resource string pool')
        strings = _string_pool(pools[0])
        packages = [chunk for kind, _, chunk in chunks if kind == 0x200]
        if len(packages) != _u32(data, 8) or not 1 <= len(packages) <= 64:
            raise LibraryCheckError('Invalid Android resource package count')
        arrays, values = [], {}
        for package in packages:
            package_header = _u16(package, 2)
            if package_header < 284:
                raise LibraryCheckError('Truncated Android resource package')
            package_id = _u32(package, 8)
            type_start, key_start = _u32(package, 268), _u32(package, 276)
            type_offset = _u32(package, 284) if package_header >= 288 else 0
            child_chunks = list(_chunks(package, package_header, len(package)))
            starts, position = {}, package_header
            for child_kind, child_header, chunk in child_chunks:
                starts[position] = (child_kind, chunk)
                position += len(chunk)
            if (type_start not in starts or starts[type_start][0] != 1
                    or key_start not in starts or starts[key_start][0] != 1):
                raise LibraryCheckError('Missing package type/key string pool')
            types = _string_pool(starts[type_start][1])
            keys = _string_pool(starts[key_start][1])
            for child_kind, child_header, chunk in child_chunks:
                if child_kind != 0x201:
                    continue
                if child_header < 24:
                    raise LibraryCheckError('Truncated Android resource type')
                type_id, flags, reserved, count, entries_start = struct.unpack_from('<BBHII', chunk, 8)
                if not 1 <= type_id <= len(types) or count > 100000 or flags & ~3:
                    raise LibraryCheckError('Invalid Android resource type/flags')
                width = 2 if flags & 2 else 4
                if (flags == 3 or entries_start < child_header + count*width
                        or entries_start > len(chunk)):
                    raise LibraryCheckError('Invalid Android resource entry table')
                config_size = _u32(chunk, 20)
                if config_size < 4 or 20+config_size > child_header:
                    raise LibraryCheckError('Invalid Android resource configuration')
                config = chunk[24:20+config_size].rstrip(b'\0')
                for index in range(count):
                    entry_index = index
                    if flags & 1:
                        entry_index, offset = struct.unpack_from('<HH', chunk, child_header+index*4)
                        offset *= 4
                    elif flags & 2:
                        offset = _u16(chunk, child_header+index*2)
                        if offset == 0xffff:
                            continue
                        offset *= 4
                    else:
                        offset = _u32(chunk, child_header+index*4)
                        if offset == 0xffffffff:
                            continue
                    entry = entries_start+offset
                    if entry < entries_start or entry+8 > len(chunk):
                        raise LibraryCheckError('Resource entry is outside its type')
                    entry_size, entry_flags, key = struct.unpack_from('<HHI', chunk, entry)
                    if key >= len(keys) or entry_size < 8 or entry+entry_size > len(chunk):
                        raise LibraryCheckError('Invalid Android resource entry header')
                    type_name, name = types[type_id-1], keys[key]
                    identifier = package_id << 24 | (type_id+type_offset) << 16 | entry_index

                    def value_at(position):
                        if position+8 > len(chunk) or _u16(chunk, position) != 8:
                            raise LibraryCheckError('Invalid Android resource value')
                        return chunk[position+3], _u32(chunk, position+4)

                    if type_name == 'string' and not entry_flags & 1:
                        if entry_flags & 8:
                            raise LibraryCheckError('Compact resource strings require review')
                        values[(identifier, config)] = value_at(entry+entry_size)
                    if type_name != 'array' or name not in LIBRARY_ARRAYS:
                        continue
                    if not entry_flags & 1 or entry_size < 16:
                        raise LibraryCheckError('Qt library resource must be an array')
                    items = _u32(chunk, entry+12)
                    if items > 10000 or entry+entry_size+items*12 > len(chunk):
                        raise LibraryCheckError('Qt library array is outside its entry')
                    array_values = [value_at(entry+entry_size+i*12+4) for i in range(items)]
                    arrays.append(dict(name=name, package_id=package_id, config=config,
                                       raw_values=array_values))

        def resolve(value, config, seen=()):
            kind, value = value
            if kind == 3:
                if value >= len(strings):
                    raise LibraryCheckError('Library string index is outside its pool')
                return strings[value]
            if kind == 1 and value not in seen and len(seen) < 16:
                target = values.get((value, config), values.get((value, b'')))
                if target is not None:
                    return resolve(target, config, (*seen, value))
            raise LibraryCheckError('Qt library array contains an unresolved string reference')

        result = []
        for array in arrays:
            result.append(dict(name=array['name'], package_id=array['package_id'],
                configuration=array['config'].hex() or 'default',
                values=[resolve(value, array['config']) for value in array['raw_values']]))
        if any(name not in {array['name'] for array in result} for name in LIBRARY_ARRAYS):
            raise LibraryCheckError('Missing compiled Qt library arrays')
        return result
    except (IndexError, UnicodeError, struct.error, OverflowError) as error:
        raise LibraryCheckError('Malformed compiled Qt library resources: '+str(error)) from error


def inspect_apk(path, abi='arm64-v8a'):
    """Report every referenced library unavailable to the release installer."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', abi):
        raise LibraryCheckError('Invalid Android ABI name')
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) > 20000 or len(names) != len(set(names)):
                raise LibraryCheckError('APK entries are excessive or duplicated')
            resource = archive.getinfo('resources.arsc')
            if resource.file_size > MAX_RESOURCE_BYTES:
                raise LibraryCheckError('resources.arsc exceeds validation limit')
            arrays = compiled_library_arrays(archive.read(resource))
            names = set(names)
            targets, issues = [], []
            preferred_qt = 0
            for array in arrays:
                for value in array['values']:
                    if ';' not in value:
                        raise LibraryCheckError('Qt ABI-prefixed library entry is malformed')
                    entry_abi, value = value.split(';', 1)
                    if entry_abi != abi:
                        continue
                    if array['name'] == 'qt_libs':
                        preferred_qt += 1
                    libraries = value.split(':') if array['name'] == 'load_local_libs' else [value]
                    for library in libraries:
                        filename = library if library.endswith('.so') else 'lib'+library+'.so'
                        member = f'lib/{abi}/{filename}'
                        installable = bool(re.fullmatch(r'lib[A-Za-z0-9_.+-]+\.so', filename))
                        packaged = member in names
                        target = dict(array=array['name'], configuration=array['configuration'],
                                      library=library, member=member, packaged=packaged,
                                      release_installable=installable)
                        targets.append(target)
                        if not installable:
                            issues.append(dict(code='not_release_installable', member=member,
                                array=array['name'], message='Release native libraries must have a lib*.so basename'))
                        elif not packaged:
                            issues.append(dict(code='missing_preload_library', member=member,
                                array=array['name'], message='Compiled Qt preload target is absent from the APK'))
            if not preferred_qt:
                raise LibraryCheckError('Qt runtime array has no libraries for '+abi)
            return dict(ok=not issues, abi=abi, arrays=arrays, targets=targets, issues=issues,
                        checked_targets=len(targets), device_launch_tested=False)
    except (zipfile.BadZipFile, KeyError, RuntimeError) as error:
        raise LibraryCheckError('Cannot inspect APK Qt libraries: '+str(error)) from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', type=Path, required=True)
    parser.add_argument('--abi', default='arm64-v8a')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    try:
        report = inspect_apk(args.apk, args.abi)
    except (LibraryCheckError, OSError, ValueError) as error:
        report = dict(ok=False, error=str(error), device_launch_tested=False)
    if args.output:
        args.output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
