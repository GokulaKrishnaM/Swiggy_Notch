package com.example.swiggy_load_switch

import android.accessibilityservice.AccessibilityService
import android.content.Intent
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * Reads structured text from in.swiggy.android, sends it to /monitor, and shows a
 * Dynamic-Island style pill over Swiggy when the backend recommends a switch.
 */
class SwiggyMonitorService : AccessibilityService() {
    companion object {
        const val SWIGGY = "in.swiggy.android"
        @Volatile var instance: SwiggyMonitorService? = null
        /** Set by MainActivity's EventChannel; receives JSON strings on the main thread. */
        var listener: ((String) -> Unit)? = null
        var lastEvent: String? = null

        fun emit(type: String, data: JSONObject?) {
            val msg = JSONObject().put("type", type).apply { data?.let { put("data", it) } }.toString()
            lastEvent = msg
            Handler(Looper.getMainLooper()).post { listener?.invoke(msg) }
        }
    }

    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private lateinit var client: MonitorClient
    private var lastFingerprint = ""
    private var lastSentAt = 0L
    private var dismissedFor = ""
    private var swiggyVisible = false
    private val scan = Runnable { scanNow() }

    // overlay
    private var wm: WindowManager? = null
    private var overlay: LinearLayout? = null
    private var expanded = false
    private var showAll = false
    private var current: JSONObject? = null

    override fun onServiceConnected() {
        instance = this
        client = MonitorClient(this)
        wm = getSystemService(WINDOW_SERVICE) as WindowManager
        emit("service", JSONObject().put("connected", true))
    }

    override fun onAccessibilityEvent(e: AccessibilityEvent?) {
        val ev = e ?: return
        val pkg = ev.packageName?.toString() ?: return
        if (pkg == packageName || pkg == "com.android.systemui") return
        if (pkg != SWIGGY) {
            if (ev.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED && swiggyVisible) {
                swiggyVisible = false
                hideOverlay()
            }
            return
        }
        swiggyVisible = true
        if (!MonitorPrefs.enabled(this)) return
        // Debounce: scan once the screen stops changing for 1.2 s.
        main.removeCallbacks(scan)
        main.postDelayed(scan, 1200)
    }

    private fun scanNow() {
        if (!MonitorPrefs.enabled(this)) return
        val root = rootInActiveWindow ?: return
        if (root.packageName?.toString() != SWIGGY) return
        val obs = ScreenParser.parse(ScreenParser.collect(root)) ?: return
        val fp = ScreenParser.fingerprint(obs)
        val now = SystemClock.elapsedRealtime()
        // Throttle: same screen at most every 30 s, any screen at most every 3 s.
        if (fp == lastFingerprint && now - lastSentAt < 30_000) return
        if (now - lastSentAt < 3_000) { main.postDelayed(scan, 3_000); return }
        lastFingerprint = fp
        lastSentAt = now
        emit("observed", JSONObject().put("restaurant", obs.optString("restaurant_name"))
            .put("dishes", obs.optJSONArray("dishes")?.length() ?: 0))
        io.execute {
            try {
                val s = MonitorClient.summarize(client.observe(obs))
                emit("analysis", s)
                main.post { onAnalysis(s) }
            } catch (ex: Exception) {
                emit("error", JSONObject().put("message", ex.message ?: ex.toString()))
            }
        }
    }

    fun stopSession() {
        main.removeCallbacks(scan)
        hideOverlay()
        lastFingerprint = ""
        io.execute { client.stop() }
        emit("stopped", null)
    }

    override fun onInterrupt() {}

    override fun onDestroy() {
        instance = null
        hideOverlay()
        io.execute { client.stop() }
        io.shutdown()
        emit("service", JSONObject().put("connected", false))
        super.onDestroy()
    }

    // ---------------------------------------------------------------- overlay over Swiggy
    private fun onAnalysis(s: JSONObject) {
        val name = s.optString("restaurant")
        if (s.optBoolean("switch_recommended") && swiggyVisible && name != dismissedFor) {
            current = s
            expanded = false
            showAll = false
            render()
        } else if (!s.optBoolean("switch_recommended")) {
            hideOverlay()
        }
    }

    private fun dp(v: Int) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics).toInt()

    private fun text(t: String, size: Float, color: Int, bold: Boolean = false) = TextView(this).apply {
        text = t
        setTextColor(color)
        textSize = size
        maxLines = 2
        if (bold) setTypeface(typeface, android.graphics.Typeface.BOLD)
    }

    private fun render() {
        val s = current ?: return
        val w = wm ?: return
        val alts = s.optJSONArray("alternatives")
        val box = overlay ?: LinearLayout(this).also {
            it.orientation = LinearLayout.VERTICAL
            it.background = GradientDrawable().apply { setColor(Color.BLACK); cornerRadius = dp(26).toFloat() }
            it.elevation = dp(8).toFloat()
            val lp = WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                PixelFormat.TRANSLUCENT,
            ).apply { gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL; y = dp(36) }
            w.addView(it, lp)
            overlay = it
        }
        box.removeAllViews()
        box.setPadding(dp(16), dp(10), dp(16), dp(10))
        val orange = Color.parseColor("#FC8019")
        val green = Color.parseColor("#4ADE80")
        val n = alts?.length() ?: 0

        if (!expanded) {
            box.addView(text("🔥 ${s.optString("restaurant")} is busy · $n faster option${if (n == 1) "" else "s"}", 13f, Color.WHITE, true))
            box.setOnClickListener { expanded = true; render() }
            (box.layoutParams as? WindowManager.LayoutParams)?.let { it.width = WindowManager.LayoutParams.WRAP_CONTENT; w.updateViewLayout(box, it) }
            return
        }
        box.setOnClickListener(null)
        (box.layoutParams as? WindowManager.LayoutParams)?.let {
            it.width = resources.displayMetrics.widthPixels - dp(24); w.updateViewLayout(box, it)
        }
        box.setPadding(dp(16), dp(14), dp(16), dp(12))
        box.addView(text("${s.optString("restaurant")} is at peak demand", 15f, Color.WHITE, true))
        box.addView(text("Kitchen ${s.optString("level")} · same dish, faster nearby", 12f, Color.LTGRAY))
        val shown = if (showAll) n else minOf(3, n)
        for (i in 0 until shown) {
            val a = alts!!.getJSONObject(i)
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(12), dp(8), dp(12), dp(8))
                background = GradientDrawable().apply { setColor(Color.parseColor("#262321")); cornerRadius = dp(14).toFloat() }
                layoutParams = LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) }
            }
            row.addView(text(a.optString("name"), 14f, Color.WHITE, true))
            val pd = a.optDouble("price_diff")
            val price = if (pd < 0) " · ₹${(-pd).toInt()} cheaper" else if (pd > 0) " · ₹${pd.toInt()} more" else ""
            row.addView(text("${a.optString("dish")} · ${a.optDouble("eta_min").toInt()} min", 12f, Color.LTGRAY))
            row.addView(text("saves ~${a.optDouble("saving_min").toInt()} min$price", 12f, green, true))
            row.setOnClickListener { openApp(a.optString("outlet_id")) }
            box.addView(row)
        }
        val actions = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setPadding(0, dp(10), 0, 0)
        }
        if (!showAll && n > 3) actions.addView(text("Load more (${n - 3})", 13f, orange, true).apply {
            setPadding(dp(8), dp(4), dp(24), dp(4)); setOnClickListener { showAll = true; render() }
        })
        actions.addView(text("Keep original", 13f, Color.LTGRAY).apply {
            setPadding(dp(8), dp(4), dp(8), dp(4))
            setOnClickListener { dismissedFor = s.optString("restaurant"); hideOverlay() }
        })
        box.addView(actions)
    }

    private fun openApp(outletId: String) {
        emit("open_alternative", JSONObject().put("outlet_id", outletId))
        startActivity(Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            putExtra("outlet_id", outletId)
        })
        hideOverlay()
    }

    private fun hideOverlay() {
        overlay?.let { v -> try { wm?.removeView(v) } catch (_: Exception) {} }
        overlay = null
        expanded = false
    }
}
