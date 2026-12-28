Battle keeper 1.0.0 - setup files

The application Replay Radar installs this mod and creates its settings file. Without settings.json the mod does
nothing. In file and folder names the application is called WotReplayRadar.

1-what-the-application-writes
  settings.json                 The settings file as the application writes it on Windows. Only the user name in the
                                paths was replaced, by "Player".
  FileSystemClientModFiles.cs   The application's code that installs the mod. InstallAsync creates the folders, writes
                                settings.json and copies the package. DeletePackages and DeleteSettings remove them.
  AtomicFile.cs                 The helper that writes a file as a whole.
  These are two files of a larger program, for reading; they do not compile alone.

  When the player presses the install button, the application writes for a game in C:\Games\World_of_Tanks_EU:
    C:\Games\World_of_Tanks_EU\mods\2.4.2.2\wrr.battle_keeper_1.0.0.wotmod
    C:\Games\World_of_Tanks_EU\mods\configs\wrr.battle_keeper\settings.json
  and creates the two folders for the mod's output:
    %LOCALAPPDATA%\WotReplayRadar\mod-battles\570444382ec03494
    %LOCALAPPDATA%\WotReplayRadar\mod-status
  The name 570444382ec03494 is made from the path of the game folder, so it differs for another path.

2-ready-to-test
  The submitted package with a settings file for a test. Unlike the application's file, this one was written by hand:
  it keeps the output inside the game folder, so that no path has to be edited.
  1. Copy the folder "mods" into the game folder (World of Tanks 2.4.2.2).
  2. Start the game. mods/configs/wrr.battle_keeper/test-status.json appears and lists what the mod found.
  3. Play a battle to its end. By design a .wrrbattle file appears in mods/configs/wrr.battle_keeper/test-battles.
  4. To see its content:  python 3-mod-source/read_battle.py <file>   (Python 2.7 or 3)
  To remove: close the game, delete the package and the folder mods/configs/wrr.battle_keeper.

3-mod-source
  The whole source of the mod and its build script. "python build.py" with CPython 2.7.18 gives the same bytes as the
  submitted package. SHA-256: 22d11a9c8a5cac5436f4d1dbac936302f989f30206141a1a7661c66f090c0b76
  The same source also builds a .mtmod package for the other game the application supports.

WHAT IT CHANGES WHILE THE GAME RUNS
  - If replay recording is off, it starts the game's own recorder for the session. The saved setting stays as it is.
    It copies the recording to its output folder and deletes its own recording, replays/wrr_battle_keeper.wotreplay.
  - If only the last battle is recorded, it copies that replay to its output folder and leaves the original.
  - It empties, in memory, the client's list of modes whose replays are discarded
    (ARENA_GUI_TYPE.REPLAY_DISABLE_RANGE), so that the player's own replays of those modes stay.
  - After a battle left early it asks for the results in the garage through the client's battleResultsCache.get,
    the call behind the game's results window.
  It replaces no client function, shows nothing, changes no game file and opens no network connection of its own.
  The saved results include the nicknames of the players in the battle, as a replay does. They stay on the computer.

TESTED
  The mod loads in World of Tanks 2.4.2.2. Saving a battle is tested outside the game only, not yet in a live battle.

Not affiliated with or endorsed by Wargaming.
