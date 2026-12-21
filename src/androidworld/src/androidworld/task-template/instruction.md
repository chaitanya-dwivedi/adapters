You are operating an Android phone (a Pixel 6 emulator, Android 13) that is running in an isolated companion service connected via `adb`. Complete the following task on the phone:

{goal}

## How to interact with the phone

- The emulator (`emulator-5554`) is started automatically and pre-initialized for the task. If `adb devices` shows no device, wait a moment or run `/opt/aw/wait_for_emulator.sh`.
- Use `adb` (device `emulator-5554`) to observe and control the phone, for example:
  - screenshot: `adb exec-out screencap -p > /tmp/screen.png`
  - UI hierarchy: `adb shell uiautomator dump /sdcard/ui.xml && adb shell cat /sdcard/ui.xml`
  - tap / swipe / type / keys: `adb shell input tap X Y`, `adb shell input swipe X1 Y1 X2 Y2`, `adb shell input text 'hello'`, `adb shell input keyevent KEYCODE_BACK`
- The phone's date/time is fixed by the benchmark; do not change it.
{answer_note}
The task is evaluated from the final state of the phone (and the answer file, if one is required), so leave the phone in the state described by the task.
