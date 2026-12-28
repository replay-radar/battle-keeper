# Setting up Battle keeper 1.0.0 without the application

You need the mod `wrr.battle_keeper_1.0.0.wotmod`, one folder and one text file. `<game>` is the folder of World of
Tanks, for example `C:\Games\World_of_Tanks_EU`.

1. Close the game.
2. Put `wrr.battle_keeper_1.0.0.wotmod` into `<game>\mods\2.4.2.2`.
3. In `<game>\mods\configs` create the folder `wrr.battle_keeper`, and inside it the folder `battles`. Create
   `configs` too if it is not there.
4. Put [settings.json](2-standalone-setup/mods/configs/wrr.battle_keeper/settings.json) into
   `<game>\mods\configs\wrr.battle_keeper`. Its whole content:

   ```json
   {
     "battles": "./mods/configs/wrr.battle_keeper/battles",
     "status": "./mods/configs/wrr.battle_keeper/status.json"
   }
   ```

   The paths start from the game folder, so nothing in the file has to be changed.
5. Start the game.

The result:

```
<game>
  mods
    2.4.2.2
      wrr.battle_keeper_1.0.0.wotmod
    configs
      wrr.battle_keeper
        settings.json
        battles
```

Or copy it all at once: [download the archive](https://github.com/replay-radar/battle-keeper/raw/main/wrr.battle_keeper-1.0.0-setup-files.zip) and copy
the folder `mods` from `2-standalone-setup` into `<game>`.

## How to see that it works

- After the start of the game, `status.json` appears beside `settings.json`.
- After a battle, a `.wrrbattle` file with its results appears in `battles`. If you leave a battle early, the mod may
  request the results from Wargaming later, in the garage, through the game's existing connection. The results are
  saved only on your computer.
- If replay recording is off or keeps only the last battle, a copy of the replay (`.wrrreplay`) appears there too.
- To read a `.wrrbattle` file without the application, run `python read_battle.py <file>` with
  [read_battle.py](3-mod-source/read_battle.py).

The application Replay Radar reads these files and deletes the replay copies. Without it the files stay until you delete
them.

## If nothing appears

Without `settings.json` the mod does not start. Without the folder `battles` it starts but saves no battle: it creates
neither of them itself.

## How to remove it

Close the game, then delete `wrr.battle_keeper_1.0.0.wotmod` and the folder `mods\configs\wrr.battle_keeper`.
