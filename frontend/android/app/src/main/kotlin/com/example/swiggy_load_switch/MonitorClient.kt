package com.example.swiggy_load_switch

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

class MonitorHttpError(val code: Int, msg: String) : Exception("HTTP $code: $msg")

/** Settings shared between Flutter and the accessibility service. */
object MonitorPrefs {
    private const val NAME = "swiggy_monitor"
    fun of(c: Context) = c.getSharedPreferences(NAME, Context.MODE_PRIVATE)
    fun baseUrl(c: Context) = of(c).getString("baseUrl", "http://10.0.2.2:8001")!!.trimEnd('/')
    fun apiKey(c: Context) = of(c).getString("apiKey", "")!!
    fun area(c: Context) = of(c).getString("area", "")!!
    fun preference(c: Context) = of(c).getString("preference", "balanced")!!
    fun enabled(c: Context) = of(c).getBoolean("enabled", false)
}

/** Talks to the FastAPI monitor endpoints. Call only from a background thread. */
class MonitorClient(private val ctx: Context) {
    var sessionId: String? = null
        private set

    private fun request(method: String, path: String, body: JSONObject?): JSONObject {
        val conn = URL(MonitorPrefs.baseUrl(ctx) + path).openConnection() as HttpURLConnection
        conn.requestMethod = method
        conn.connectTimeout = 6000
        conn.readTimeout = 10000
        conn.setRequestProperty("Accept", "application/json")
        val key = MonitorPrefs.apiKey(ctx)
        if (key.isNotEmpty()) conn.setRequestProperty("X-API-Key", key)
        try {
            if (body != null) {
                val bytes = body.toString().toByteArray(Charsets.UTF_8)
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.setFixedLengthStreamingMode(bytes.size) // backend requires Content-Length
                conn.outputStream.use { it.write(bytes) }
            }
            val code = conn.responseCode
            val stream = if (code >= 400) conn.errorStream else conn.inputStream
            val text = stream?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code >= 400) throw MonitorHttpError(code, text.take(300))
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    fun ensureSession(): String {
        sessionId?.let { return it }
        val body = JSONObject().put("preference", MonitorPrefs.preference(ctx))
        MonitorPrefs.area(ctx).takeIf { it.isNotBlank() }?.let { body.put("customer_area", it.take(64)) }
        val id = request("POST", "/monitor/sessions", body).getString("session_id")
        sessionId = id
        return id
    }

    fun observe(obs: JSONObject): JSONObject {
        obs.put("observed_at", isoNow())
        return try {
            request("POST", "/monitor/sessions/${ensureSession()}/observations", obs)
        } catch (e: MonitorHttpError) {
            // 404 forgotten, 409 stopped, 410 expired → open a fresh session once and retry.
            if (e.code == 404 || e.code == 409 || e.code == 410) {
                sessionId = null
                obs.put("observed_at", isoNow())
                request("POST", "/monitor/sessions/${ensureSession()}/observations", obs)
            } else throw e
        }
    }

    fun stop() {
        val id = sessionId ?: return
        sessionId = null
        try { request("DELETE", "/monitor/sessions/$id", null) } catch (_: Exception) {}
    }

    companion object {
        fun isoNow(): String = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US)
            .apply { timeZone = TimeZone.getTimeZone("UTC") }.format(Date())

        /** Compact summary of the analysis for the overlay and for Flutter. */
        fun summarize(r: JSONObject): JSONObject {
            val rest = r.optJSONObject("restaurant") ?: JSONObject()
            val cong = r.optJSONObject("congestion") ?: JSONObject()
            val rec = r.optJSONObject("recommendation") ?: JSONObject()
            val sim = cong.optJSONObject("simulated") ?: JSONObject()
            val alts = JSONArray()
            val src = rec.optJSONArray("alternatives") ?: JSONArray()
            for (i in 0 until src.length()) {
                val a = src.getJSONObject(i)
                val pair = a.optJSONArray("dish_pairs")?.optJSONObject(0)
                alts.put(JSONObject().apply {
                    put("outlet_id", a.optString("outlet_id"))
                    put("name", a.optString("name"))
                    put("area", a.optString("area"))
                    put("dish", pair?.optString("alternative_dish") ?: "")
                    put("visible_dish", pair?.optString("visible_dish") ?: "")
                    put("similarity", a.optDouble("similarity", 0.0))
                    put("eta_min", a.optDouble("estimated_delivery_min", 0.0))
                    put("saving_min", a.optDouble("estimated_saving_min", 0.0))
                    put("price_diff", a.optDouble("price_difference", 0.0))
                    put("rating", a.optDouble("rating", 0.0))
                    put("load_after", a.optDouble("load_after_order", 0.0))
                    if (!a.isNull("incentive")) put("incentive", a.optString("incentive"))
                })
            }
            return JSONObject().apply {
                put("observation_status", r.optString("observation_status"))
                put("restaurant", rest.optString("name", ""))
                put("restaurant_status", rest.optString("status", ""))
                put("level", cong.optString("level", ""))
                put("load", sim.optDouble("load", 0.0))
                put("eta_min", sim.optDouble("estimated_delivery_min_for_visible_dishes", 0.0))
                put("kitchen_wait_min", sim.optDouble("kitchen_wait_min", 0.0))
                put("status", rec.optString("status", ""))
                put("switch_recommended", rec.optBoolean("switch_recommended", false))
                put("alternatives", alts)
                put("message", (rec.optJSONArray("reasons")?.optString(0)) ?: rest.optString("message", ""))
                put("at", isoNow())
            }
        }
    }
}
