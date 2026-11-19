#!/usr/bin/env bash
# Turns off "launch at login" and stops the background clipper. Your clips are not touched.
LABEL="com.afkclipper"; PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "Stopped the background clipper."
rm -f "$PLIST" && echo "Launch at login is off."
