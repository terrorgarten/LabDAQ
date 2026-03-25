# Built-In Runtime Plugins

This folder is the built-in runtime plugin library that LabDAQ scans automatically.

The files in this folder are part of the distributed application and can be:

- edited
- removed
- replaced
- extended with new `.py` plugin files

If a config references a plugin type that is not currently available from the loaded plugin files, LabDAQ will report that when loading or validating the configuration.

This folder is also the source of truth for the shipped plugin set during development.
