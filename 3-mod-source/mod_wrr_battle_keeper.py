# -*- coding: utf-8 -*-
"""Keeps the player's battles for WoT Replay Radar while that application is closed.

It keeps the results, and the replays the game would lose.

Python 2.7, loaded by the game client from ``gui/mods``. One source serves World of Tanks and Mir Tankov; the
build writes the provider in. The mod listens to events the client already raises and asks for results by the call
the results window makes. Where the player's setting leaves recording off, it starts the client's own recorder for the
session. It replaces no client function, changes no saved setting, shows nothing and opens no connection. It writes into
the folder its settings file names; in the replays folder it only ever deletes the recording it had made under its own
name. docs/CLIENT_MOD_FILES.md describes what it writes.
"""
import datetime
import errno
import hashlib
import json
import os
import shutil
import struct
import time
import zlib
from functools import partial, wraps
from itertools import count

import BigWorld

MOD_VERSION = '1.0.0'
PROVIDER = '__WRR_PROVIDER__'
SETTINGS_PATH = os.path.join('.', 'mods', 'configs', 'wrr.battle_keeper', 'settings.json')

FILE_SIGNATURE = 'WRRB'
FILE_VERSION = 1
# Signature, format version, length of the JSON, length of its compressed form, SHA-256 of the compressed form.
FILE_HEADER = struct.Struct('<4sIII32s')
MAX_JSON_BYTES = 32 * 1024 * 1024
EXTENSION = '.wrrbattle'
WAITING_EXTENSION = '.waiting' + EXTENSION
# No replay of the game has this extension, so nothing takes the mod's copy for one, or a replay for the copy.
REPLAY_EXTENSION = '.wrrreplay'
TEMPORARY_EXTENSION = '.tmp'
TEMPORARY_LIFE = 24 * 3600

COMPLETE = 'complete'
WAITING = 'waiting'
SUMMARY = 'summary'

FIRST_REQUEST_DELAY = 10.0
TICK = 10.0
RETRY_DELAYS = (60, 300)
COOLDOWN_DELAY = 60
ANSWER_TIMEOUT = 120
# A battle no notice has named is asked for only once it must be over, and not for ever.
UNNOTICED_AGE = 30 * 60
WAITING_LIFE = 7 * 24 * 3600
MAX_UNSAVED = 20

REPLAYS_FOLDER = os.path.join('.', 'replays')
# The name the client gives the recording the mod asked for. No replay of the player ever has it.
OWN_RECORDING = 'wrr_battle_keeper'
RECORDER_TICK = 2.0
# How long a finished recording may take to get its name.
REPLAY_LATE = 60
REPLAY_SIGNATURE = 0x11343212
REPLAY_START = struct.Struct('<3I')
# What the player's setting «record battles» sets: off is 0, all battles 2.
LAST_BATTLE = 1

# What the client takes out of a participant and blanks in the results before it writes a replay (BattleReplay.py).
ROSTER_PRIVATE = ('accountDBID', 'prebattleID', 'clanDBID', 'isPrebattleCreator', 'isAvatarReady', 'outfitCD')
PERSONAL_BLANK = ('damageEventList', 'xpReplay', 'creditsReplay', 'tmenXPReplay', 'flXPReplay', 'goldReplay',
                  'crystalReplay', 'eventCoinReplay', 'bpcoinReplay', 'freeXPReplay', 'avatarDamageEventList',
                  'equipCoinReplay', 'battlePassPointsReplay')
if PROVIDER == 'lesta':
    PERSONAL_BLANK += ('paragonCoinsReplay',)


def _plain(value):
    """Copies a client value into what JSON holds; what JSON cannot hold becomes null, which is unknown."""
    if value is None or isinstance(value, (bool, unicode)):
        return value
    if isinstance(value, (int, long)):
        return int(value)
    if isinstance(value, float):
        return float(value) if value - value == 0 else None
    if isinstance(value, str):
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return None
    if isinstance(value, dict):
        return dict((_key(key), _plain(item)) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_plain(item) for item in sorted(value)]
    return None


def _key(key):
    # The client writes a tuple by str(), and json writes a number as its digits.
    if isinstance(key, unicode):
        return key
    if key is None or isinstance(key, bool):
        return json.dumps(key).decode('ascii')
    return str(key).decode('utf-8', 'replace')


def _results_block(results):
    block = _plain(results)
    for rows in (block.get('vehicles') or {}).values():
        for row in rows or ():
            if row is not None:
                row['damageEventList'] = None
    for personal in (block.get('personal') or {}).values():
        if personal is None:
            continue
        for field in PERSONAL_BLANK:
            personal[field] = None
        for currency in (personal.get('currencies') or {}).values():
            currency['replay'] = None
        if PROVIDER == 'wargaming' and personal.get('outfit'):
            personal['outfit'] = None
    if block.get('common') is not None:
        block['common']['accountCompDescr'] = None
    return block


def encode(document):
    """Gives the bytes of a battle file."""
    text = json.dumps(document, separators=(',', ':'))
    if len(text) > MAX_JSON_BYTES:
        raise ValueError('The battle is larger than its file may be.')
    body = zlib.compress(text, 6)
    return FILE_HEADER.pack(FILE_SIGNATURE, FILE_VERSION, len(text), len(body), hashlib.sha256(body).digest()) + body


def decode(data):
    """Reads back a battle file this version wrote; raises ValueError for anything else."""
    if len(data) < FILE_HEADER.size:
        raise ValueError('The battle file is cut short.')
    signature, version, length, packed, digest = FILE_HEADER.unpack(data[:FILE_HEADER.size])
    body = data[FILE_HEADER.size:]
    if signature != FILE_SIGNATURE or version != FILE_VERSION or length > MAX_JSON_BYTES:
        raise ValueError('The battle file has another format.')
    if len(body) != packed or hashlib.sha256(body).digest() != digest:
        raise ValueError('The battle file is damaged.')
    text = zlib.decompressobj().decompress(body, length + 1)
    if len(text) != length:
        raise ValueError('The battle file is damaged.')
    return json.loads(text)


class _Store(object):
    """The folder of battle files. A file is complete or absent: it gets its name once it is whole."""

    def __init__(self, folder):
        self._folder = folder
        # What could not be written yet, by file name: the disk may have room later.
        self._unsaved = {}

    def name(self, account, arena, waiting):
        return '%s-%d-%d%s' % (PROVIDER, account, arena, WAITING_EXTENSION if waiting else EXTENSION)

    def waiting(self):
        """Gives (account, arena) of the battles that wait for results, and removes what a crash left half written."""
        found = set()
        if not os.path.isdir(self._folder):
            return found
        for name in os.listdir(self._folder):
            if not name.startswith(PROVIDER + '-'):
                continue
            path = os.path.join(self._folder, name)
            if name.endswith((EXTENSION + TEMPORARY_EXTENSION, REPLAY_EXTENSION + TEMPORARY_EXTENSION)):
                if time.time() - os.path.getmtime(path) > TEMPORARY_LIFE:
                    os.remove(path)
            elif name.endswith(WAITING_EXTENSION):
                parts = name[:-len(WAITING_EXTENSION)].split('-')
                if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                    continue
                if self.exists(name[:-len(WAITING_EXTENSION)] + EXTENSION):
                    os.remove(path)
                else:
                    found.add((int(parts[1]), int(parts[2])))
        return found

    def load(self, name):
        if name in self._unsaved:
            return decode(self._unsaved[name])
        with open(os.path.join(self._folder, name), 'rb') as stream:
            return decode(stream.read())

    def save(self, name, data):
        """Writes a file; keeps its bytes for a later try and raises when that fails.

        A final file replaces the one that waits, which goes only once the final one is whole: a crash or a full disk
        leaves the battle in one of the two.
        """
        try:
            self._write(name, data)
        except Exception:
            if name in self._unsaved or len(self._unsaved) < MAX_UNSAVED:
                self._unsaved[name] = data
            raise
        self._unsaved.pop(name, None)
        if not name.endswith(WAITING_EXTENSION):
            waiting = name[:-len(EXTENSION)] + WAITING_EXTENSION
            self._unsaved.pop(waiting, None)
            path = os.path.join(self._folder, waiting)
            if os.path.isfile(path):
                os.remove(path)

    def save_again(self):
        # The final file of a battle first ('.waiting' sorts before '.wrrbattle'): it takes the waiting one's place.
        for name in sorted(self._unsaved, reverse=True):
            if name in self._unsaved:
                self.save(name, self._unsaved[name])

    def exists(self, name):
        return name in self._unsaved or os.path.isfile(os.path.join(self._folder, name))

    def is_open(self):
        # The application makes the folder. Without it nothing is wanted.
        return os.path.isdir(self._folder)

    def copy_replay(self, source, account, arena):
        """Copies a finished replay. A battle left and entered again has one recording for each time."""
        stem = '%s-%d-%d' % (PROVIDER, account, arena)
        names = (stem + ('-%d' % part if part > 1 else '') + REPLAY_EXTENSION for part in count(1))
        name = next(name for name in names if not os.path.exists(os.path.join(self._folder, name)))
        with open(source, 'rb') as stream:
            self._write_whole(name, lambda target: shutil.copyfileobj(stream, target, 1024 * 1024))

    def _write(self, name, data):
        if not os.path.isfile(os.path.join(self._folder, name)):
            self._write_whole(name, lambda target: target.write(data))

    def _write_whole(self, name, write):
        if not self.is_open():
            raise IOError('The folder of the battles is missing.')
        path = os.path.join(self._folder, name)
        temporary = path + TEMPORARY_EXTENSION
        try:
            with open(temporary, 'wb') as stream:
                write(stream)
            os.rename(temporary, path)
        except Exception:
            if os.path.isfile(temporary):
                os.remove(temporary)
            raise


class _Status(object):
    """What the application shows of the mod: its version, what works in this client and the last battle kept."""

    def __init__(self, path):
        self._path = path
        self._content = {'format': 1, 'provider': PROVIDER, 'mod': MOD_VERSION, 'startedAt': int(time.time()),
                         'lastBattle': self._last_battle(), 'lastError': None}

    def update(self, **values):
        self._content.update(values)
        try:
            self._write()
        except Exception as error:
            _log('the status was not written: %s' % type(error).__name__)

    def _last_battle(self):
        try:
            with open(self._path, 'rb') as stream:
                return json.loads(stream.read()).get('lastBattle')
        except Exception:
            return None

    def _write(self):
        temporary = self._path + TEMPORARY_EXTENSION
        with open(temporary, 'wb') as stream:
            stream.write(json.dumps(self._content, sort_keys=True))
        # Python 2 on Windows does not rename over a file.
        if os.path.isfile(self._path):
            os.remove(self._path)
        os.rename(temporary, self._path)


class _Battle(object):
    """The mod's own copy of what the client forgets when the player leaves the battle."""

    def __init__(self, player):
        self.arena_id = int(player.arenaUniqueID)
        self.entered = time.time()
        self.kept = False
        self.account = None
        self.header = None
        self.vehicles = None
        self.statistics = None
        # The arena is held because the client takes it from the player before it says that the battle was left.
        self._arena = player.arena
        self._name = player.name
        self._gameplay = player.arenaTypeID >> 16
        self._vehicle_id = 0

    def observe(self, account, settings):
        rows = self._arena.vehicles
        if not rows:
            return
        self._vehicle_id = getattr(BigWorld.player(), 'playerVehicleID', 0) or self._vehicle_id
        own = rows.get(self._vehicle_id) or {}
        self.account = account or own.get('accountDBID') or self.account
        self.vehicles = _plain(dict((key, self._participant(row)) for key, row in rows.items()))
        self.statistics = _plain(self._arena.statistics)
        if self.header is None or 'playerVehicle' not in self.header:
            started = self.header['dateTime'] if self.header else datetime.datetime.now().strftime('%d.%m.%Y %H:%M:%S')
            self.header = _plain(self._header(started, own, settings))
            self.header['vehicles'] = self.vehicles

    def _participant(self, row):
        copy = dict(item for item in row.items() if item[0] not in ROSTER_PRIVATE)
        kind = row.get('vehicleType')
        copy['vehicleType'] = kind.name if kind is not None else ''
        return copy

    def _header(self, started, own, settings):
        import ArenaType
        import constants
        kind = self._arena.arenaType
        header = {
            'dateTime': started,
            'playerName': self._name,
            'playerID': self.account or 0,
            'mapName': kind.geometry[kind.geometry.find('/') + 1:],
            'mapDisplayName': kind.name,
            'gameplayID': ArenaType.getGameplayName(self._gameplay) or self._gameplay,
            'battleType': self._arena.bonusType,
            'arenaUniqueID': self.arena_id,
            'clientVersionFromExe': _product_version(),
            'clientVersionFromXml': _client_version(),
            'regionCode': constants.AUTH_REALM,
            'serverSettings': settings,
            'hasMods': True}
        if own.get('vehicleType') is not None:
            header['playerVehicle'] = own['vehicleType'].name.replace(':', '-')
        server = _server_name()
        if server:
            header['serverName'] = server
        return header


def _product_version():
    read = getattr(BigWorld, 'wg_getProductVersion', None) or BigWorld.getProductVersion
    return read()


def _client_version():
    from helpers import getFullClientVersion
    return getFullClientVersion()


def _server_name():
    try:
        from helpers import dependency
        from skeletons.connection_mgr import IConnectionManager
        return dependency.instance(IConnectionManager).serverUserName
    except Exception:
        # A replay header may lack the name too.
        return None


def _replay_settings(player):
    """Gives the server settings a replay's header carries, by the client's own list of their names."""
    try:
        from constants_utils import getUsedInReplaysConfigKeys
        names = getUsedInReplaysConfigKeys()
    except ImportError:
        from constants import INBATTLE_CONFIGS as names
    settings = player.serverSettings
    return dict((name, settings[name]) for name in names if name in settings)


def _log(text):
    print '[wrr.battle_keeper] ' + text


def _guarded(method):
    """Keeps an error of the mod from the client. The status names its kind and place, never its text."""

    @wraps(method)
    def guard(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as error:
            self.failed(method.__name__, error)

    return guard


class _SessionRecording(object):
    """What the client's recorder is told instead of a value of the player's setting.

    The client sets the player's value again when a battle begins and does nothing where that value is in force. For
    «off» this one says that it is, so the recording runs on. «Last battle» and «all battles» differ from it, so the
    player's change of the setting takes effect at once and the recording is the player's own from then on.
    """

    def __init__(self):
        # «Off» is in force until the recorder has taken this value.
        self.holds = False

    def __eq__(self, other):
        return other is self or (self.holds and other in (0, False))

    def __ne__(self, other):
        return not self == other

    __hash__ = None


class _Recorder(object):
    """The client's recorder of replays, and the files it leaves of the battles the player does not record for good."""

    def __init__(self, store):
        self._store = store
        self._session = None
        # The recording of the last battle: path, whether the mod asked for it, the battle, when to give it up.
        self._finished = None

    def start(self):
        """Records from here on, where the player's setting has just left the recorder off."""
        recorder = _replay_control()
        if recorder.isAutoRecordingEnabled or not self._store.is_open():
            return
        left = _replay_path(OWN_RECORDING)
        if self._finished is None and os.path.isfile(left):
            # An earlier recording no battle could be told for, or the game stopped before it was taken.
            os.remove(left)
        session = _SessionRecording()
        # The name is given before the recorder starts, as the client gives its own.
        recorder.setResultingFileName(OWN_RECORDING, True)
        recorder.enableAutoRecordingBattles(session)
        session.holds = True
        self._session = session

    def stop(self):
        if self._session is not None:
            self._session.holds = False

    def finish(self, battle):
        """Notes the recording of a battle the player has just left; the client closed it a moment before."""
        import BattleReplay
        self._finished = None
        mode = _replay_control().isAutoRecordingEnabled
        own = self._session is not None and mode is self._session
        # «All battles» keeps every replay by itself.
        if own or mode == LAST_BATTLE:
            name = OWN_RECORDING if own else BattleReplay.FIXED_REPLAY_FILENAME
            self._finished = _replay_path(name), own, battle, time.time() + REPLAY_LATE

    def forget(self):
        self._finished = None

    def take(self):
        """Copies the noted recording into the folder of the battles; does nothing while it is not there yet."""
        if self._finished is None:
            return
        path, own, battle, until = self._finished
        late = time.time() > until
        try:
            if not _is_recording_of(path, battle):
                if late:
                    self._finished = None
                return
            self._store.copy_replay(path, battle.account, battle.arena_id)
        except (IOError, OSError) as error:
            # Something may hold the file for a moment. A copy the disk has no room for is given up.
            if not late and error.errno != errno.ENOSPC:
                return
            self._finished = None
            if own:
                os.remove(path)
            raise
        self._finished = None
        if own:
            os.remove(path)


def _replay_path(name):
    import BattleReplay
    return os.path.join(REPLAYS_FOLDER, name + BattleReplay.REPLAY_FILE_EXTENSION)


def _is_recording_of(path, battle):
    """Tells a finished recording of a battle from what an earlier battle left under the same name."""
    # A file's time may be coarser than the clock.
    if not os.path.isfile(path) or os.path.getmtime(path) < battle.entered - 2:
        return False
    with open(path, 'rb') as stream:
        start = stream.read(REPLAY_START.size)
        if len(start) != REPLAY_START.size:
            return False
        signature, blocks, length = REPLAY_START.unpack(start)
        if signature != REPLAY_SIGNATURE or not blocks or length > MAX_JSON_BYTES:
            return False
        try:
            header = json.loads(stream.read(length))
        except ValueError:
            return False
    return ((header.get('playerID'), header.get('mapName')) == (battle.account, battle.header['mapName']) and
            header.get('arenaUniqueID', battle.arena_id) == battle.arena_id)


class Keeper(object):
    """Follows the player between the garage and the battle."""

    def __init__(self, store, status):
        self._store = store
        self._status = status
        self._recorder = _Recorder(store)
        self._records = False
        self._recorder_timer = None
        self._subscriptions = []
        self._battle = None
        self._account = None
        self._settings = {}
        self._in_garage = False
        self._waiting = set()
        self._notices = {}
        self._attempts = {}
        self._due = {}
        self._asked = None
        self._asked_at = 0
        self._timer = None

    @_guarded
    def start(self):
        hooks = self._find_hooks()
        battle = ('replayPlayback', 'onAvatarBecomePlayer', 'onAvatarReady', 'onArenaPeriodChange')
        works = {'results': _all(hooks, battle + ('onBattleResultsReceived',)),
                 'earlyExit': _all(hooks, battle + ('onAvatarBecomeNonPlayer', 'onAccountBecomePlayer',
                                                    'onAccountBecomeNonPlayer', 'onAccountShowGUI',
                                                    'onChatMessageReceived', 'battleResultsCache')),
                 'replays': _all(hooks, battle + ('onAvatarBecomeNonPlayer', 'onAccountShowGUI',
                                                  'onAccountBecomeNonPlayer', 'replayRecorder'))}
        self._records = works['replays']
        if any(works.values()):
            self._subscribe(hooks)
        self._keep_all_modes()
        self._status.update(clientVersion=_plain(_client_version()), hooks=hooks, works=works)
        self._waiting = self._store.waiting()

    @_guarded
    def stop(self):
        for event, listener in self._subscriptions:
            event -= listener
        self._subscriptions = []
        if self._timer is not None:
            BigWorld.cancelCallback(self._timer)
            self._timer = None
        self._stop_recorder_ticks()
        self._in_garage = False
        # The player may close the game from the battle.
        self.on_battle_left()
        self._recorder.stop()

    def failed(self, place, error):
        try:
            detail = {'at': int(time.time()), 'place': place, 'kind': type(error).__name__,
                      'code': getattr(error, 'errno', None)}
            _log('%(place)s: %(kind)s %(code)s' % detail)
            self._status.update(lastError=detail)
        except Exception:
            pass

    @_guarded
    def on_battle_entered(self, *_):
        import BattleReplay
        self._battle = None
        self._recorder.forget()
        # A replay being watched raises the same events.
        if not BattleReplay.isPlaying():
            self._battle = _Battle(BigWorld.player())

    @_guarded
    def on_battle_changed(self, *_):
        if self._battle is not None and not self._battle.kept:
            self._battle.observe(self._account, self._settings)

    @_guarded
    def on_results(self, is_player, results):
        battle = self._battle
        if battle is None or battle.kept or not is_player or results.get('arenaUniqueID') != battle.arena_id:
            return
        battle.observe(self._account, self._settings)
        if battle.header is None or not battle.account:
            raise ValueError('The battle has no roster.')
        battle.kept = True
        document = self._document(COMPLETE, battle.account, battle.arena_id, 'end', battle.header)
        document['results'] = [_results_block(results), battle.vehicles, battle.statistics]
        # The player may have left this battle once and come back.
        self._forget((battle.account, battle.arena_id))
        self._keep(document)

    @_guarded
    def on_battle_left(self, *_):
        battle, self._battle = self._battle, None
        if battle is None:
            return
        if not battle.kept:
            self._keep_left(battle)
        self._keep_replay(battle)

    @_guarded
    def _keep_replay(self, battle):
        if self._records and battle.header is not None and battle.account:
            self._recorder.finish(battle)
            self._recorder.take()

    @_guarded
    def _keep_left(self, battle):
        battle.observe(self._account, self._settings)
        if battle.header is None or not battle.account:
            return
        key = (battle.account, battle.arena_id)
        # A battle left twice keeps its first file; one whose results are here needs none.
        if self._store.exists(self._store.name(key[0], key[1], False)):
            return
        self._waiting.add(key)
        document = self._document(WAITING, battle.account, battle.arena_id, 'left', battle.header)
        document['left'] = [battle.vehicles, battle.statistics]
        self._keep(document)

    @_guarded
    def on_account(self, *_):
        self._settings = _replay_settings(BigWorld.player())
        self._keep_all_modes()

    @_guarded
    def on_garage(self, *_):
        self._account = int(BigWorld.player().databaseID)
        self._in_garage = True
        self._schedule(FIRST_REQUEST_DELAY)
        if self._records:
            self._schedule_recorder()
        self._store.save_again()

    @_guarded
    def on_garage_left(self, *_):
        self._in_garage = False
        self._asked = None
        self._stop_recorder_ticks()
        self._recorder.take()

    @_guarded
    def on_recorder_tick(self):
        """Looks at the recorder in the garage: the client applies the player's setting there after a while."""
        self._recorder_timer = None
        if not self._in_garage:
            return
        self._schedule_recorder()
        self._recorder.take()
        self._recorder.start()

    def _schedule_recorder(self):
        if self._recorder_timer is None:
            self._recorder_timer = BigWorld.callback(RECORDER_TICK, self.on_recorder_tick)

    def _stop_recorder_ticks(self):
        if self._recorder_timer is not None:
            BigWorld.cancelCallback(self._recorder_timer)
            self._recorder_timer = None

    @_guarded
    def _keep_all_modes(self):
        """Empties the client's list of modes whose replays it deletes. The modes add themselves as the client loads."""
        if self._records and PROVIDER == 'wargaming':
            del _discarded_modes()[:]

    @_guarded
    def on_notice(self, _, message, *__):
        data = getattr(message, 'data', None)
        if not isinstance(data, dict):
            return
        arena = data.get('arenaUniqueID')
        for key in self._waiting:
            if key[1] == arena:
                self._notices[arena] = data
                # The battle is over now, so an earlier refusal says nothing.
                self._attempts.pop(key, None)
                self._due.pop(key, None)
                self._schedule(TICK)

    @_guarded
    def on_tick(self):
        self._timer = None
        if not self._in_garage:
            return
        now = time.time()
        if self._asked is not None and now - self._asked_at > ANSWER_TIMEOUT:
            self._refused(self._asked)
        if self._asked is None:
            key = next((key for key in sorted(self._waiting) if self._may_ask(key, now)), None)
            if key is not None:
                self._ask(key, now)
        if any(self._still_asks(key, now) for key in self._waiting):
            self._schedule(TICK)

    def _still_asks(self, key, now):
        return (key[0] == self._account and self._attempts.get(key, 0) <= len(RETRY_DELAYS) and
                now - _started(key[1]) < WAITING_LIFE)

    def _may_ask(self, key, now):
        return (self._still_asks(key, now) and now >= self._due.get(key, 0) and
                (key[1] in self._notices or now - _started(key[1]) > UNNOTICED_AGE))

    def _ask(self, key, now):
        if not self._store.exists(self._store.name(key[0], key[1], True)):
            self._forget(key)
            return
        self._asked, self._asked_at = key, now
        BigWorld.player().battleResultsCache.get(key[1], partial(self.on_answer, key))

    @_guarded
    def on_answer(self, key, code, results, *_):
        import AccountCommands
        if self._asked == key:
            self._asked = None
        if key not in self._waiting:
            return
        if isinstance(results, dict) and results.get('arenaUniqueID') == key[1]:
            self._complete(key, results)
        elif code in [getattr(AccountCommands, name, None)
                      for name in ('RES_COOLDOWN', 'RES_RATE_LIMIT_COOLDOWN', 'RES_NON_PLAYER')]:
            self._due[key] = time.time() + COOLDOWN_DELAY
        else:
            self._refused(key)

    def _refused(self, key):
        self._asked = None
        attempts = self._attempts[key] = self._attempts.get(key, 0) + 1
        if attempts <= len(RETRY_DELAYS):
            self._due[key] = time.time() + RETRY_DELAYS[attempts - 1]
        elif key[1] in self._notices:
            document = self._from_waiting(key, SUMMARY)
            document['notice'] = _plain(self._notices[key[1]])
            self._replace(key, document)

    def _complete(self, key, results):
        document = self._from_waiting(key, COMPLETE)
        document['results'] = [_results_block(results)] + document.pop('left')
        self._replace(key, document)

    def _from_waiting(self, key, status):
        document = self._store.load(self._store.name(key[0], key[1], True))
        document['source'].update(status=status, writtenAt=int(time.time()))
        return document

    def _replace(self, key, document):
        self._forget(key)
        self._keep(document)

    def _forget(self, key):
        self._waiting.discard(key)
        self._notices.pop(key[1], None)
        self._attempts.pop(key, None)
        self._due.pop(key, None)

    def _document(self, status, account, arena, roster_at, header):
        return {'source': {'provider': PROVIDER, 'mod': MOD_VERSION, 'accountId': account, 'arenaUniqueId': arena,
                           'status': status, 'rosterAt': roster_at, 'writtenAt': int(time.time())},
                'header': header}

    def _keep(self, document):
        began = time.clock()
        source = document['source']
        name = self._store.name(source['accountId'], source['arenaUniqueId'], source['status'] == WAITING)
        self._store.save(name, encode(document))
        self._status.update(lastBattle={'startedAt': _started(source['arenaUniqueId']), 'status': source['status'],
                                        'keptAt': source['writtenAt'],
                                        'milliseconds': int((time.clock() - began) * 1000)})

    def _schedule(self, delay):
        if self._timer is None and self._in_garage:
            self._timer = BigWorld.callback(delay, self.on_tick)

    def _find_hooks(self):
        hooks = {}
        for name, source, listener in self._listeners():
            hooks[name] = self._hook(partial(_event, source, name))
        hooks['replayPlayback'] = self._hook(_replay_playback)
        hooks['battleResultsCache'] = self._hook(_results_cache)
        hooks['replayRecorder'] = self._hook(_replay_start)
        if PROVIDER == 'wargaming':
            hooks['REPLAY_DISABLE_RANGE'] = self._hook(lambda: _discarded_modes().append)
        return hooks

    def _hook(self, find):
        try:
            return callable(find())
        except Exception:
            return False

    def _listeners(self):
        return (('onAvatarBecomePlayer', _player_events, self.on_battle_entered),
                ('onAvatarReady', _player_events, self.on_battle_changed),
                ('onArenaPeriodChange', _player_events, self.on_battle_changed),
                ('onBattleResultsReceived', _player_events, self.on_results),
                ('onAvatarBecomeNonPlayer', _player_events, self.on_battle_left),
                ('onAccountBecomePlayer', _player_events, self.on_account),
                ('onAccountShowGUI', _player_events, self.on_garage),
                ('onAccountBecomeNonPlayer', _player_events, self.on_garage_left),
                ('onChatMessageReceived', _service_channel, self.on_notice))

    def _subscribe(self, hooks):
        for name, source, listener in self._listeners():
            if hooks[name]:
                event = _event(source, name)
                event += listener
                self._subscriptions.append((event, listener))


def _all(hooks, names):
    return all(hooks[name] for name in names)


def _started(arena):
    # The low half of an arena's id is the time it was made (BattleResultsCache.getFolderName).
    return int(arena & 0xFFFFFFFFL)


def _player_events():
    from PlayerEvents import g_playerEvents
    return g_playerEvents


def _service_channel():
    from messenger.proto.events import g_messengerEvents
    return g_messengerEvents.serviceChannel


def _event(source, name):
    return getattr(source(), name)


def _replay_playback():
    import BattleReplay
    return BattleReplay.isPlaying


def _replay_control():
    import BattleReplay
    return BattleReplay.g_replayCtrl


def _replay_start():
    import BattleReplay
    recorder = _replay_control()
    for owner, name in ((recorder, 'isAutoRecordingEnabled'), (recorder, 'setResultingFileName'),
                        (BattleReplay, 'FIXED_REPLAY_FILENAME'), (BattleReplay, 'REPLAY_FILE_EXTENSION')):
        getattr(owner, name)
    return recorder.enableAutoRecordingBattles


def _discarded_modes():
    from constants import ARENA_GUI_TYPE
    return ARENA_GUI_TYPE.REPLAY_DISABLE_RANGE


def _results_cache():
    # The package only imports the module's name from shared_utils, so it has no module of its own to import from.
    from account_helpers import BattleResultsCache
    return BattleResultsCache.BattleResultsCache.get


g_keeper = None


def init():
    """Called by the client's mod loader."""
    global g_keeper
    try:
        with open(SETTINGS_PATH, 'rb') as stream:
            settings = json.loads(stream.read().decode('utf-8-sig'))
        g_keeper = Keeper(_Store(settings['battles']), _Status(settings['status']))
        g_keeper.start()
        _log('%s started' % MOD_VERSION)
    except Exception as error:
        _log('not started: %s' % type(error).__name__)


def fini():
    """Called by the client's mod loader when the game closes."""
    global g_keeper
    keeper, g_keeper = g_keeper, None
    if keeper is not None:
        keeper.stop()
