# -*- coding: utf-8 -*-
"""Builds the packages of the client mod, one for each game, with the same bytes on every run and system.

    python2.7 src/ClientMod/build.py           writes src/ClientMod/package
    python2.7 src/ClientMod/build.py --check   fails when the packages there are not what the source gives

It needs CPython 2.7.18, whose bytecode both clients load. The packages are committed, so nothing else needs it.
"""
import imp
import io
import marshal
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
MODULE = 'mod_wrr_battle_keeper'
MODULE_FOLDER = 'res/scripts/client/gui/mods/'
PACKAGES = (('wargaming', '.wotmod'), ('lesta', '.mtmod'))
# The time a zip entry and a compiled module carry says nothing here, so it is always the same.
ENTRY_TIME = (1980, 1, 1, 0, 0, 0)


def read(name):
    with io.open(os.path.join(ROOT, name), encoding='utf-8', newline=None) as stream:
        return stream.read().encode('utf-8')


def compile_module(provider):
    source = read(MODULE + '.py')
    token = "'__WRR_PROVIDER__'"
    if source.count(token) != 1:
        raise SystemExit('The source does not name its provider once.')
    code = compile(source.replace(token, repr(provider)), 'gui/mods/%s.py' % MODULE, 'exec', 0, True)
    return imp.get_magic() + b'\0\0\0\0' + marshal.dumps(code)


def package(provider):
    """Gives the bytes of a package: a zip whose entries are stored, as the client's loader requires."""
    entries = [('meta.xml', read('meta.xml'))]
    parts = MODULE_FOLDER.strip('/').split('/')
    entries += [('/'.join(parts[:count + 1]) + '/', b'') for count in range(len(parts))]
    entries.append((MODULE_FOLDER + MODULE + '.pyc', compile_module(provider)))
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_STORED) as archive:
        for name, content in entries:
            entry = zipfile.ZipInfo(name, ENTRY_TIME)
            entry.create_system = 0
            archive.writestr(entry, content)
    return output.getvalue()


def version():
    module = re.search(r"^MOD_VERSION = '([0-9.]+)'$", read(MODULE + '.py'), re.M).group(1)
    if '<version>%s</version>' % module not in read('meta.xml'):
        raise SystemExit('The module and meta.xml give different versions.')
    return module


def main(arguments):
    if sys.version_info[:3] != (2, 7, 18):
        raise SystemExit('The build needs CPython 2.7.18.')
    folder = os.path.join(ROOT, 'package')
    expected = dict(('wrr.battle_keeper_%s%s' % (version(), extension), package(provider))
                    for provider, extension in PACKAGES)
    if arguments == ['--check']:
        present = {}
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), 'rb') as stream:
                present[name] = stream.read()
        if present != expected:
            raise SystemExit('The committed packages are not what the source gives: run src/ClientMod/build.py.')
        print 'The packages are what the source gives.'
        return
    if arguments:
        raise SystemExit(__doc__)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    for name in os.listdir(folder):
        os.remove(os.path.join(folder, name))
    for name, content in expected.items():
        with open(os.path.join(folder, name), 'wb') as stream:
            stream.write(content)
        print '%s: %d bytes' % (name, len(content))


if __name__ == '__main__':
    main(sys.argv[1:])
