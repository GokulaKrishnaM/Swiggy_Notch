# Live Swiggy monitor – build & test (Windows)

## 1. One-time: generate the rest of the Android project
The repo had no `android/` folder. The files added here (manifest, Kotlin service, XML) are kept;
`flutter create` only adds the missing Gradle files and does not overwrite existing ones.

```powershell
cd C:\Academics\Swiggy_hackathon\frontend
flutter create --org com.example --platforms=android .
flutter pub get
```
The package must stay `com.example.swiggy_load_switch` (it matches the Kotlin folder).

## 2. Run the backend so the phone can reach it
```powershell
cd C:\Academics\Swiggy_hackathon\backend\backend
uvicorn app.main:app --host 0.0.0.0 --port 8001
```
- Emulator: backend URL `http://10.0.2.2:8001` (already the default).
- Real phone (same Wi-Fi): `http://<PC IPv4 from ipconfig>:8001`, and allow port 8001 in Windows Firewall.
- Or over USB: `adb reverse tcp:8001 tcp:8001`, then use `http://127.0.0.1:8001`.
- If `MONITOR_API_KEY` is set, enter it in the app.

## 3. Install and run
```powershell
adb devices
flutter run
```
Swiggy must be installed on the same device (`in.swiggy.android`). An emulator needs a Play Store image.

## 4. Turn it on
1. In the app, tap the orange radar button (bottom right) → **Live Swiggy monitor**.
2. Tap **Grant** → Accessibility → *Installed apps* → **Load Switch – Swiggy monitor** → on.
   (Android 13+: if it is greyed out, open App info → ⋮ → *Allow restricted settings* first.)
3. Back in the app, set the backend URL and switch **Monitor Swiggy now** on.
4. Open Swiggy and go to a restaurant menu. After ~1 s the screen is read and sent.
   When the backend answers `switch_recommended: true`, a black pill appears over Swiggy:
   tap it → top 3 alternatives, **Load more**, **Keep original**. Tapping an alternative opens our app,
   whose Notch shows the same alert.

## 5. Debug
```powershell
adb logcat | findstr /i "swiggy_load_switch AccessibilityService"
```
The monitor page shows the last status (`Read <restaurant> · N dishes`, backend errors, etc.).
Backend side: `GET /monitor/sessions/{id}` shows what was received.

## Notes
- Only `restaurant_name, area, rating, dishes[{name, price, diet_marker}], observed_at, ocr_confidence` are sent.
  Edit boxes, password fields, e-mails and 10+ digit numbers are never read or sent.
- Duplicate screens are skipped (same screen ≤ every 30 s, any screen ≤ every 3 s).
- Turning the switch off calls `DELETE /monitor/sessions/{id}`.
- Swiggy's restaurant name must exist in the backend dataset to be "matched"; unknown restaurants are
  reported, never forced. For a reliable demo, open a restaurant that is in the dataset and run
  `/demo/start` (Simulate rush) so it is overloaded.
- Demo only: Google Play does not allow accessibility services used for this purpose, so install from your PC.
