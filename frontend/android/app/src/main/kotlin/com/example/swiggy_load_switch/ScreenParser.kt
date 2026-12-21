package com.example.swiggy_load_switch

import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONArray
import org.json.JSONObject

/** One visible text item from the Swiggy screen. Only short UI labels are kept. */
data class Item(val text: String, val desc: String, val viewId: String)

/**
 * Turns the Swiggy accessibility tree into the structured observation that
 * POST /monitor/sessions/{id}/observations accepts. Never keeps raw screen text:
 * only restaurant_name, area, rating and dishes[{name, price, diet_marker}].
 */
object ScreenParser {
    private val PRICE = Regex("""₹\s?([\d,]+(?:\.\d{1,2})?)""")
    private val RATING = Regex("""^([0-5](?:\.\d)?)\s*(?:★|\(|$)""")
    private val KM_AREA = Regex("""^([A-Za-z][A-Za-z .'-]{1,60}?)\s*[,|•·]\s*[\d.]+\s*km""", RegexOption.IGNORE_CASE)
    private val EMAIL = Regex("""[\w.+-]+@[\w-]+\.[\w.-]+""")
    private val LONG_DIGITS = Regex("""(?:\d[ -]?){10,}""")
    private val LETTERS = Regex("""[A-Za-z]{2,}""")
    private val GENERIC = setOf(
        "add", "added", "customisable", "customizable", "bestseller", "must try", "veg", "non-veg", "egg",
        "search", "menu", "offers", "view cart", "cart", "home", "back", "share", "favourite", "favorite",
        "recommended", "top picks", "more", "less", "browse menu", "delivery", "free delivery", "new",
        "pure veg", "veg only", "ratings", "reviews", "info", "filters", "sort", "outlet", "swiggy",
    )

    private const val MAX_NODES = 600

    fun collect(root: AccessibilityNodeInfo): List<Item> {
        val out = ArrayList<Item>()
        val stack = ArrayDeque<Pair<AccessibilityNodeInfo, Int>>()
        stack.addLast(root to 0)
        var seen = 0
        while (stack.isNotEmpty() && seen < MAX_NODES) {
            val (n, depth) = stack.removeLast()
            seen++
            // Never read input boxes or password fields (search text, addresses, phone numbers).
            if (n.isEditable || n.isPassword) continue
            if (n.isVisibleToUser) {
                val t = n.text?.toString()?.trim().orEmpty()
                val d = n.contentDescription?.toString()?.trim().orEmpty()
                if ((t.isNotEmpty() || d.isNotEmpty()) && t.length <= 160 && d.length <= 160) {
                    out.add(Item(t, d, n.viewIdResourceName.orEmpty()))
                }
            }
            if (depth < 40) {
                for (i in n.childCount - 1 downTo 0) n.getChild(i)?.let { stack.addLast(it to depth + 1) }
            }
        }
        return out
    }

    private fun safe(s: String) = !EMAIL.containsMatchIn(s) && !LONG_DIGITS.containsMatchIn(s)

    private fun dietOf(s: String): String? {
        val l = s.lowercase()
        return when {
            l.contains("non-veg") || l.contains("non veg") || l.contains("nonveg") -> "non-veg"
            l.contains("egg") -> "egg"
            Regex("""\bveg\b""").containsMatchIn(l) -> "veg"
            else -> null
        }
    }

    private fun looksLikeName(s: String): Boolean {
        if (s.length < 3 || s.length > 120) return false
        if (!LETTERS.containsMatchIn(s) || !safe(s)) return false
        if (PRICE.containsMatchIn(s) || RATING.containsMatchIn(s)) return false
        val l = s.lowercase()
        if (l in GENERIC) return false
        if (l.endsWith("min") || l.endsWith("mins") || l.contains(" km") || l.contains("% off") || l.contains("off upto")) return false
        if (l.startsWith("only on") || l.startsWith("free ") || l.contains("item") && l.contains("cart")) return false
        return true
    }

    /** Returns the observation JSON, or null when the screen is not a Swiggy restaurant/menu page. */
    fun parse(items: List<Item>): JSONObject? {
        if (items.isEmpty()) return null
        val firstPrice = items.indexOfFirst { PRICE.containsMatchIn(it.text) }

        // Restaurant name: prefer a node whose resource id says so, else the first plausible title before the first price.
        var conf = 0.9
        var name = items.firstOrNull {
            val id = it.viewId.lowercase()
            (id.contains("restaurant_name") || id.contains("restaurantname") || id.contains("outlet_name")) && looksLikeName(it.text)
        }?.text
        if (name == null) {
            conf = 0.7
            val limit = if (firstPrice > 0) firstPrice else minOf(items.size, 15)
            name = items.subList(0, limit).firstOrNull { looksLikeName(it.text) && it.text.length <= 60 }?.text
        }
        if (name == null) return null

        var rating: Double? = null
        var area: String? = null
        for (it in items.take(40)) {
            val s = it.text.ifEmpty { it.desc }
            if (rating == null) RATING.find(s)?.let { m -> rating = m.groupValues[1].toDoubleOrNull()?.takeIf { r -> r in 0.0..5.0 } }
            if (area == null) KM_AREA.find(s)?.let { m -> area = m.groupValues[1].trim().take(64).takeIf(::safe) }
        }

        val dishes = JSONArray()
        val usedNames = HashSet<String>()
        items.forEachIndexed { i, it ->
            val m = PRICE.find(it.text) ?: return@forEachIndexed
            if (dishes.length() >= 40) return@forEachIndexed
            val price = m.groupValues[1].replace(",", "").toDoubleOrNull() ?: return@forEachIndexed
            var dishName: String? = null
            var diet: String? = null
            for (j in i - 1 downTo maxOf(0, i - 5)) {
                val c = items[j]
                if (diet == null) diet = dietOf(c.desc) ?: if (c.text.length <= 12) dietOf(c.text) else null
                if (dishName == null && looksLikeName(c.text) && c.text != name) dishName = c.text
                if (dishName != null && diet != null) break
                if (PRICE.containsMatchIn(c.text)) break // reached the previous dish
            }
            val dn = dishName ?: return@forEachIndexed
            if (!usedNames.add(dn.lowercase())) return@forEachIndexed
            dishes.put(JSONObject().apply {
                put("name", dn.take(120))
                put("price", price)
                if (diet != null) put("diet_marker", diet)
            })
        }
        if (dishes.length() == 0 && rating == null) return null

        return JSONObject().apply {
            put("restaurant_name", name.take(120))
            area?.let { put("area", it) }
            rating?.let { put("rating", it) }
            put("dishes", dishes)
            put("ocr_confidence", conf)
        }
    }

    /** Same screen content → same key, so repeated scroll events are not re-sent. */
    fun fingerprint(o: JSONObject): String {
        val d = o.optJSONArray("dishes") ?: JSONArray()
        val sb = StringBuilder(o.optString("restaurant_name"))
        for (i in 0 until d.length()) sb.append('|').append(d.getJSONObject(i).optString("name"))
        return sb.toString()
    }
}
