# Shader Wallpaper package manager

This manager installs an already-built Plasma package under the upstream plugin
ID. It does not build the engine, change the selected wallpaper, restart Plasma,
modify separate shader user data, or provide a standalone renderer. Plasma and
its Qt/KDE dependencies must be compatible with the bundled engine.

```
python3 standalone-manager/manage.py install --package /path/to/package
python3 standalone-manager/manage.py uninstall
```

The AppImage invokes install by default. Run it with `uninstall` to opt in to
cleanup and restoration. No GUI dialog is shown. `ldd -r` checks host library
resolution without `LD_LIBRARY_PATH` and `LD_PRELOAD` before install.
This does not prove that the plugin is ABI-compatible or that it renders.

The existing user package is moved into a private, same-filesystem manager
folder before replacement, and restored on uninstall. Updates preserve the
first original backup. Each tree is fingerprinted: if the installed package
or original backup changes, the manager refuses to overwrite or remove it.
Symlinked or foreign-owned trees are also refused. Journaled interrupted
operations recover on the next manager run when their contents match; otherwise
recovery stops without deleting unexpected files. A lock on the wallpaper root
directory serializes operations on Linux; the manager removes its own directory
after uninstall only when it is empty. Unexpected files remain untouched.
An interrupted copy may be retained in a quarantine directory for manual
inspection; uninstall reports it and leaves it intact. Parent directories
created when missing, such as `plasma/wallpapers`, are not removed.
Deleting the AppImage itself does not invoke this manager; run the `uninstall`
command first if you want cleanup.

The manager preserves the external shader data directory. Its checks and
same-filesystem renames protect against interrupted processes, not all storage
or power failures. A package loaded by an existing Plasma process may need a
session restart to take effect.

Run the tests with `python3 -m unittest discover -s standalone-manager -v`.
