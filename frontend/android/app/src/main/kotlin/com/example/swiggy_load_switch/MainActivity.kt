package com.example.swiggy_load_switch

import android.content.ComponentName
import android.content.Intent
import android.provider.Settings
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        val messenger = flutterEngine.dartExecutor.binaryMessenger

        MethodChannel(messenger, "swiggy_monitor/control").setMethodCallHandler { call, result ->
            when (call.method) {
                "isServiceEnabled" -> result.success(isServiceEnabled())
                "openAccessibilitySettings" -> {
                    startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    result.success(null)
                }
                "configure" -> {
                    val e = MonitorPrefs.of(this).edit()
                    call.argument<String>("baseUrl")?.let { e.putString("baseUrl", it.trim()) }
                    call.argument<String>("apiKey")?.let { e.putString("apiKey", it.trim()) }
                    call.argument<String>("area")?.let { e.putString("area", it) }
                    call.argument<String>("preference")?.let { e.putString("preference", it) }
                    e.apply()
                    result.success(null)
                }
                "setEnabled" -> {
                    val on = call.argument<Boolean>("enabled") ?: false
                    MonitorPrefs.of(this).edit().putBoolean("enabled", on).apply()
                    if (!on) SwiggyMonitorService.instance?.stopSession()
                    result.success(on)
                }
                "getState" -> result.success(mapOf(
                    "serviceEnabled" to isServiceEnabled(),
                    "monitoring" to MonitorPrefs.enabled(this),
                    "baseUrl" to MonitorPrefs.baseUrl(this),
                    "area" to MonitorPrefs.area(this),
                    "lastEvent" to SwiggyMonitorService.lastEvent,
                    "openOutletId" to intent?.getStringExtra("outlet_id"),
                ))
                else -> result.notImplemented()
            }
        }

        EventChannel(messenger, "swiggy_monitor/events").setStreamHandler(object : EventChannel.StreamHandler {
            override fun onListen(args: Any?, sink: EventChannel.EventSink) {
                SwiggyMonitorService.listener = { sink.success(it) }
            }
            override fun onCancel(args: Any?) { SwiggyMonitorService.listener = null }
        })
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
    }

    private fun isServiceEnabled(): Boolean {
        val wanted = ComponentName(this, SwiggyMonitorService::class.java).flattenToString()
        val list = Settings.Secure.getString(contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES) ?: return false
        return list.split(':').any { it.equals(wanted, ignoreCase = true) }
    }
}
