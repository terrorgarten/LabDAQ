# Config UI (mainwindow)

- when starting acquisition with disconencted devices, a CLI nontypeexception puopsup instead of user friendly modal.
Remake exception handling in the UI with sepcific exceptions for each possible case.

- when acq is running and user changes something in the config, the acq is in incosistent state and is possible to start again even though its already running. Cant bind sessions to already occupied VISA layer resources.

- Renaming signals in the COnfiguration phase - the signal or device renames do not update other configuration elements that are using them. A change to signal name or device names needs to update all elements that use them.

- Plogtting groups - should automatically inherit the global plot settings (long run etc) with override being possible in the plotting group configuration panel. But default should be shared with the plot settings. This needs to be changed to a more consistent state across these two elements.

- Change the default device naming. Use address and the device type, eg DMM6500-GPIB0::1 instead of dev1..

- Plugin configuration modal - must not allow empty field on output signal name. Actually, it must never allow empty signals. Also, remove the plugin ID - should always autogenerate.

- Logs in the system logs i nthe main ui should also show date and time instead of just the time.

# Features

- Enable the plots from the Live UI to be saved to a file for viewing later. Use best practice, inherit file naming, and generate timestamp in the filename.

# Verifications

Verify data stability, so that we can run indefinitely without overpopulating memory.