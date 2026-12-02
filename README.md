# EcoFlow

# EcoFlow for eisy / IoX

Monitor EcoFlow power stations and switch their AC, USB and 12V outputs on and off from your eisy.

**Supported models:** Delta 2 and Delta Max (original). Delta Pro Ultra is planned. Other models are skipped and the plugin log says so.

**Status: version 0.1.4, early testing.** Reading the account's device list and each station's readings works against a real EcoFlow account, and the AC, USB and 12V on/off commands have been confirmed working on a real Delta 2 and a real Delta Max. The reading names and command formats came from the Apache-2.0 licensed `tolwi/hassio-ecoflow-cloud` device documentation. The Time to Full and Time to Empty minutes were compared with the EcoFlow app and matched. Expect small fixes.

## How it works

EcoFlow has no local network interface, so the plugin uses EcoFlow's cloud Open API. You need a free developer **Access Key** and **Secret Key** from https://developer.ecoflow.com (choose the United States region and sign in with your EcoFlow app login; approval can take a day or more).

1. Install the plugin.
2. Open its configuration page and enter `access_key` and `secret_key`. Leave `region` as `auto`.
3. Press **Discover**. One node appears per supported power station.

## What each node shows

Battery level, output power, input power, solar input, time to full, time to empty, whether AC / USB / 12V outputs are on, and whether the station is online.

Time to Full and Time to Empty are each shown as two values, Hours and Minutes. For example 10494 minutes from EcoFlow shows as 174 hours and 54 minutes. These are EcoFlow's own estimates. While a station is neither charging nor discharging, EcoFlow reports a very large number (a Delta 2 showed 98 hours 59 minutes while idle).

**Upgrading from 0.1.3:** the single "Time to Full" and "Time to Empty" minutes values were replaced by the Hours and Minutes values. Programs that used the old values need to be changed.

## Commands

AC Output On/Off, USB Output On/Off, 12V DC Output On/Off, Query. Turning AC off cuts power to anything plugged into AC sockets. Query re-reads the station and re-sends every value.

## Notes

- Region `auto` tries EcoFlow's global, North America/Asia-Pacific and Europe servers and remembers the one that accepts your key. You can force `global`, `na_apac` or `eu`.
- The station is read once a minute (the short poll). A few seconds after a station's node is first created, the plugin sends every value once more so nothing is left at 0.
- **Log level.** This plugin never writes your Access Key or Secret Key to its own log lines. However, the eisy's platform library records the settings you save in `logs/debug.log` in the plugin folder when its log level is DEBUG, and new plugins start at DEBUG. From version 0.1.3, when the plugin starts and finds DEBUG it asks the platform to switch to INFO. It does nothing if the level is already INFO or any other level. Settings saved while DEBUG was on, and the moments before the switch at each start, can still be in the log, so keep that log private, don't post it anywhere, and replace your EcoFlow keys if it is ever shared.
- A Delta 2 Max or other model that reports the same reading names could be mistaken for a Delta 2 or Delta Max. Only connect models you know are supported.

## License Notice

This plugin's development referenced the following source(s), whose license is not on the standard permissive allowlist. Review their license terms before relying on or redistributing this plugin:

- [udi-presenceUnifi-nodeserver/unifi_poly.py at main · UniversalDevicesInc-PG3/udi-presenceUnifi-nodeserver · GitHub](https://github.com/UniversalDevicesInc-PG3/udi-presenceUnifi-nodeserver/blob/main/unifi_poly.py) -- license: GPL-3.0

See LICENSE.md for full third-party attribution.
