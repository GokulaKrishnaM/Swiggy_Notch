import 'dart:async';
import 'package:flutter/material.dart';
import 'api_service.dart';
import 'main.dart' show ctrl, isLight, ink, ink70, ink60;

// ---------------------------------------------------------------- food photos (Unsplash ids)
const foodPhotos = {
  'biryani': '1563379091339-03b21ab4a4f8',
  'pulao': '1596797038530-2c107229654b',
  'fried rice': '1603133872878-684f208fb84b',
  'noodle': '1585032226651-759b368d7246',
  'chowmein': '1585032226651-759b368d7246',
  'manchurian': '1645696301019-35adcc18fc56',
  'momo': '1534422298391-e4f8c172dddb',
  'burger': '1568901346375-23c9450c58cd',
  'pizza': '1513104890138-7c749659a591',
  'pasta': '1621996346565-e3dbc646d9a9',
  'sandwich': '1528735602780-2552fd46c7af',
  'roll': '1626700051175-6818013e1d4f',
  'wrap': '1626700051175-6818013e1d4f',
  'shawarma': '1529006557810-274b9b2fc783',
  'dosa': '1630383249896-424e482df921',
  'idli': '1589301760014-d929f3979dbc',
  'vada': '1630383249896-424e482df921',
  'paneer': '1631452180519-c014fe946bc7',
  'butter chicken': '1603894584373-5ac82b2ae398',
  'chicken': '1598515214211-89d3c73ae83b',
  'mutton': '1545247181-516773cae754',
  'fish': '1519708227418-c8fd9a32b7a2',
  'prawn': '1565680018434-b513d5e5fd47',
  'egg': '1482049016688-2d3e1b311543',
  'dal': '1546833999-b9f581a1996d',
  'thali': '1567188040759-fb8a883dc6d8',
  'meals': '1567188040759-fb8a883dc6d8',
  'roti': '1565557623262-b51c2513a641',
  'naan': '1565557623262-b51c2513a641',
  'paratha': '1601050690597-df0568f70950',
  'samosa': '1601050690597-df0568f70950',
  'salad': '1512621776951-a57141f2eefd',
  'soup': '1547592166-23ac45744acd',
  'fries': '1573080496219-bb080dd4f877',
  'ice cream': '1497034825429-c343d7c6a68f',
  'cake': '1578985545062-69928b1d9587',
  'brownie': '1606313564200-e75d5e30476c',
  'gulab': '1601303516534-bf6e5a1d6f9b',
  'sweet': '1601303516534-bf6e5a1d6f9b',
  'coffee': '1509042239860-f550ce710b93',
  'tea': '1544787219-7f47ccb76574',
  'juice': '1600271886742-f049cd451bba',
  'shake': '1572490122747-3968b75cc699',
  'lassi': '1572490122747-3968b75cc699',
};

/// Picks the best photo for any dish name by keyword (most specific keys are listed first).
String foodImg(String name, {int w = 500}) {
  final n = name.toLowerCase();
  for (final e in foodPhotos.entries) {
    if (n.contains(e.key)) return 'https://images.unsplash.com/photo-${e.value}?auto=format&fit=crop&w=$w&q=70';
  }
  return 'https://images.unsplash.com/photo-1504674900247-0877df9cc836?auto=format&fit=crop&w=$w&q=70';
}

String categoryOf(String name) {
  final n = name.toLowerCase();
  bool any(List<String> k) => k.any(n.contains);
  if (any(['biryani', 'pulao', 'rice', 'noodle', 'chowmein', 'manchurian'])) return 'Rice & Noodles';
  if (any(['burger', 'pizza', 'pasta', 'sandwich', 'roll', 'wrap', 'shawarma'])) return 'Fast Food';
  if (any(['dosa', 'idli', 'vada', 'meals', 'uttapam', 'pongal'])) return 'South Indian';
  if (any(['ice cream', 'cake', 'brownie', 'gulab', 'sweet', 'halwa', 'kheer'])) return 'Desserts';
  if (any(['coffee', 'tea', 'juice', 'shake', 'lassi', 'soda'])) return 'Beverages';
  if (any(['momo', 'samosa', 'salad', 'soup', 'fries', 'pakoda', 'chaat'])) return 'Snacks';
  return 'Curries & Breads';
}

const _cats = ['All', 'Rice & Noodles', 'Fast Food', 'South Indian', 'Curries & Breads', 'Snacks', 'Desserts', 'Beverages'];

const _orange = Color(0xFFFC8019);
Color get _bg => isLight ? const Color(0xFFF6F3F0) : const Color(0xFF1B1816);
Color get _card => isLight ? ink : const Color(0xFF262321);
Color get _line => isLight ? const Color(0xFFE7E0DA) : const Color(0xFF3A3532);

class _Item {
  final String id, name, category;
  final int price;
  final bool veg;
  final double rating;
  final String time;
  final String badge;
  final DishItem? dish; // set when it comes from the backend
  _Item(this.id, this.name, this.category, this.price, this.veg, this.rating, this.time, this.badge, [this.dish]);

  factory _Item.fromDish(DishItem d) {
    final eta = (d.prepMin + 15).round();
    final r = d.rating ?? 4.2;
    return _Item(d.dishId, d.name, categoryOf(d.name), d.priceInr.round(), d.dietUsed == 'veg',
        r, '$eta-${eta + 5} min', r >= 4.5 ? 'Bestseller' : '', d);
  }
}

// Fallback menu (same as the HTML design) shown before the backend answers.
final _sample = <_Item>[
  for (final e in {
    'Chicken Biryani': ['Rice & Noodles', 249, false, 4.6, '25-30 min', 'Bestseller'],
    'Veg Pulao': ['Rice & Noodles', 179, true, 4.3, '20-25 min', ''],
    'Veg Fried Rice': ['Rice & Noodles', 169, true, 4.2, '20-25 min', '20% OFF'],
    'Hakka Noodles': ['Rice & Noodles', 159, true, 4.1, '20-25 min', ''],
    'Gobi Manchurian': ['Rice & Noodles', 189, true, 4.4, '25-30 min', '15% OFF'],
    'Veg Momos': ['Snacks', 129, true, 4.5, '15-20 min', 'Bestseller'],
    'Chicken Burger': ['Fast Food', 149, false, 4.4, '20-25 min', '20% OFF'],
    'Margherita Pizza': ['Fast Food', 299, true, 4.6, '25-35 min', 'Bestseller'],
    'Chicken Shawarma': ['Fast Food', 159, false, 4.7, '20-25 min', 'Bestseller'],
    'Masala Dosa': ['South Indian', 99, true, 4.6, '15-20 min', 'Bestseller'],
    'Idli Vada': ['South Indian', 69, true, 4.5, '15-20 min', ''],
    'Paneer Butter Masala': ['Curries & Breads', 239, true, 4.6, '25-30 min', 'Bestseller'],
    'Butter Chicken': ['Curries & Breads', 289, false, 4.8, '25-35 min', 'Bestseller'],
    'Mutton Curry': ['Curries & Breads', 349, false, 4.6, '30-40 min', 'Chef Special'],
    'Dal Tadka': ['Curries & Breads', 159, true, 4.4, '20-25 min', ''],
    'Butter Naan': ['Curries & Breads', 55, true, 4.5, '15-20 min', ''],
    'Samosa': ['Snacks', 49, true, 4.5, '15-20 min', '20% OFF'],
    'French Fries': ['Snacks', 99, true, 4.4, '15-20 min', 'Popular'],
    'Chocolate Brownie': ['Desserts', 139, true, 4.6, '15-20 min', 'Popular'],
    'Gulab Jamun': ['Desserts', 89, true, 4.5, '15-20 min', ''],
    'Cold Coffee': ['Beverages', 99, true, 4.6, '10-15 min', 'Bestseller'],
    'Mango Lassi': ['Beverages', 79, true, 4.4, '10-15 min', ''],
  }.entries)
    _Item(e.key, e.key, e.value[0] as String, e.value[1] as int, e.value[2] as bool, e.value[3] as double,
        e.value[4] as String, e.value[5] as String),
];

/// Swiggy-style menu grid: search, category chips, veg filter, photo cards, ADD stepper, cart bar.
class MenuPage extends StatefulWidget {
  const MenuPage({super.key});
  @override
  State<MenuPage> createState() => _MenuPageState();
}

class _MenuPageState extends State<MenuPage> {
  final search = TextEditingController();
  String cat = 'All';
  bool vegOnly = false;
  bool loading = false;
  List<_Item> items = _sample;
  final cart = <String, int>{};
  final known = <String, _Item>{for (final i in _sample) i.id: i};
  Timer? debounce;

  @override
  void initState() {
    super.initState();
    _loadMenu();
  }

  @override
  void dispose() {
    debounce?.cancel();
    search.dispose();
    super.dispose();
  }

  // Menu of the current backend outlet, else the sample list.
  void _loadMenu() {
    if (ctrl.menu.isNotEmpty) {
      setState(() => items = ctrl.menu.map(_Item.fromDish).toList());
      for (final i in items) {
        known[i.id] = i;
      }
    }
  }

  void _onSearch(String q) {
    debounce?.cancel();
    debounce = Timer(const Duration(milliseconds: 350), () async {
      if (q.trim().length < 2) {
        setState(() => items = ctrl.menu.isNotEmpty ? ctrl.menu.map(_Item.fromDish).toList() : _sample);
        return;
      }
      setState(() => loading = true);
      try {
        final res = await ctrl.api.searchDishes(q.trim(), limit: 30);
        if (!mounted) return;
        setState(() => items = res.map(_Item.fromDish).toList());
      } catch (_) {
        final l = q.toLowerCase();
        if (mounted) setState(() => items = _sample.where((i) => i.name.toLowerCase().contains(l)).toList());
      } finally {
        if (mounted) setState(() => loading = false);
      }
      for (final i in items) {
        known[i.id] = i;
      }
    });
  }

  List<_Item> get shown => items
      .where((i) => (cat == 'All' || i.category == cat) && (!vegOnly || i.veg))
      .toList();

  int get count => cart.values.fold(0, (a, b) => a + b);
  int get total => cart.entries.fold(0, (a, e) => a + (known[e.key]?.price ?? 0) * e.value);

  void add(_Item i, int d) {
    setState(() {
      final n = (cart[i.id] ?? 0) + d;
      if (n <= 0) {
        cart.remove(i.id);
      } else {
        cart[i.id] = n;
      }
    });
    // First add of a real backend dish → run the load check, so the Notch can alert.
    if (d > 0 && i.dish != null && cart[i.id] == 1) ctrl.selectSearchResult(i.dish!);
  }

  @override
  Widget build(BuildContext context) {
    final list = shown;
    return Scaffold(
      backgroundColor: _bg,
      body: SafeArea(
        child: Stack(children: [
          CustomScrollView(slivers: [
            SliverToBoxAdapter(child: _header()),
            SliverToBoxAdapter(child: _chips()),
            SliverToBoxAdapter(
              child: Padding(
                padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
                child: Text(
                  '${cat == 'All' ? 'All Dishes' : cat} · ${list.length} ${list.length == 1 ? 'dish' : 'dishes'}'
                  '${vegOnly ? ' (Veg only)' : ''}',
                  style: TextStyle(color: ink, fontSize: 18, fontWeight: FontWeight.w800),
                ),
              ),
            ),
            if (loading)
              const SliverToBoxAdapter(
                  child: Padding(padding: EdgeInsets.all(24), child: Center(child: CircularProgressIndicator(color: _orange)))),
            if (!loading && list.isEmpty) SliverToBoxAdapter(child: _empty()),
            SliverPadding(
              padding: const EdgeInsets.fromLTRB(12, 0, 12, 110),
              sliver: SliverGrid(
                gridDelegate: const SliverGridDelegateWithMaxCrossAxisExtent(
                    maxCrossAxisExtent: 260, mainAxisSpacing: 12, crossAxisSpacing: 12, childAspectRatio: 0.66),
                delegate: SliverChildBuilderDelegate((c, i) => _cardFor(list[i]), childCount: list.length),
              ),
            ),
          ]),
          if (count > 0) Positioned(left: 16, right: 16, bottom: 16, child: _cartBar()),
        ]),
      ),
    );
  }

  Widget _header() => Padding(
        padding: const EdgeInsets.fromLTRB(16, 56, 16, 8),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            IconButton(
                onPressed: () => Navigator.maybePop(context),
                icon: Icon(Icons.arrow_back, color: ink)),
            const Text('Swiggy', style: TextStyle(color: _orange, fontSize: 24, fontWeight: FontWeight.w800)),
            const Spacer(),
            Text('Delivering in 25–35 mins', style: TextStyle(color: ink60, fontSize: 12)),
          ]),
          const SizedBox(height: 10),
          Row(children: [
            Expanded(
              child: TextField(
                controller: search,
                onChanged: (q) {
                  setState(() {});
                  _onSearch(q);
                },
                style: TextStyle(color: ink),
                decoration: InputDecoration(
                  hintText: 'Search biryani, pizza, dosa, coffee...',
                  hintStyle: TextStyle(color: ink60),
                  prefixIcon: Icon(Icons.search, color: ink60),
                  suffixIcon: search.text.isEmpty
                      ? null
                      : IconButton(
                          icon: Icon(Icons.close, color: ink60),
                          onPressed: () {
                            search.clear();
                            _onSearch('');
                          }),
                  filled: true,
                  fillColor: _card,
                  contentPadding: const EdgeInsets.symmetric(vertical: 12),
                  border: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide.none),
                ),
              ),
            ),
            const SizedBox(width: 8),
            GestureDetector(
              onTap: () => setState(() => vegOnly = !vegOnly),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 13),
                decoration: BoxDecoration(
                  color: vegOnly ? const Color(0x2216A34A) : _card,
                  borderRadius: BorderRadius.circular(14),
                  border: Border.all(color: vegOnly ? Colors.green : _line),
                ),
                child: Row(children: [
                  _vegMark(true),
                  const SizedBox(width: 6),
                  Text('Veg', style: TextStyle(color: vegOnly ? Colors.green : ink70, fontWeight: FontWeight.w700)),
                ]),
              ),
            ),
          ]),
        ]),
      );

  Widget _chips() => SizedBox(
        height: 44,
        child: ListView(
          scrollDirection: Axis.horizontal,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
          children: [
            for (final c in _cats)
              Padding(
                padding: const EdgeInsets.only(right: 8),
                child: GestureDetector(
                  onTap: () => setState(() => cat = c),
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                    decoration: BoxDecoration(
                      color: cat == c ? _orange : _card,
                      borderRadius: BorderRadius.circular(20),
                      border: Border.all(color: cat == c ? _orange : _line),
                    ),
                    child: Text(c,
                        style: TextStyle(
                            color: cat == c ? Colors.black : ink70, fontSize: 13, fontWeight: FontWeight.w700)),
                  ),
                ),
              ),
          ],
        ),
      );

  Widget _vegMark(bool veg) => Container(
        width: 14,
        height: 14,
        decoration: BoxDecoration(
            border: Border.all(color: veg ? Colors.green : Colors.red, width: 2), borderRadius: BorderRadius.circular(3)),
        child: Center(
            child: Container(
                width: 6, height: 6, decoration: BoxDecoration(color: veg ? Colors.green : Colors.red, shape: BoxShape.circle))),
      );

  Widget _photo(String name, {double? h, double? w, double r = 0}) => ClipRRect(
        borderRadius: BorderRadius.circular(r),
        child: Image.network(foodImg(name),
            height: h,
            width: w,
            fit: BoxFit.cover,
            errorBuilder: (_, __, ___) => Container(
                height: h,
                width: w,
                color: const Color(0xFF3A2A1E),
                child: const Icon(Icons.rice_bowl, color: _orange))),
      );

  Widget _cardFor(_Item i) {
    final qty = cart[i.id] ?? 0;
    final ratingColor = i.rating >= 4.5 ? const Color(0xFF16A34A) : i.rating >= 4.2 ? const Color(0xFF22C55E) : Colors.amber;
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(color: _card, borderRadius: BorderRadius.circular(18), border: Border.all(color: _line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Expanded(
          flex: 11,
          child: Stack(fit: StackFit.expand, children: [
            _photo(i.name),
            const DecoratedBox(
                decoration: BoxDecoration(
                    gradient: LinearGradient(
                        begin: Alignment.bottomCenter, end: Alignment.topCenter, colors: [Colors.black87, Colors.transparent]))),
            if (i.badge.isNotEmpty)
              Positioned(
                left: 8,
                top: 8,
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 3),
                  decoration: BoxDecoration(
                      color: i.badge.contains('OFF') ? Colors.blue : i.badge == 'Bestseller' ? _orange : Colors.white,
                      borderRadius: BorderRadius.circular(6)),
                  child: Text(i.badge.toUpperCase(),
                      style: TextStyle(
                          fontSize: 9,
                          fontWeight: FontWeight.w900,
                          color: i.badge.contains('OFF') || i.badge == 'Bestseller' ? Colors.white : Colors.black)),
                ),
              ),
            Positioned(
              left: 8,
              right: 8,
              bottom: 6,
              child: Row(children: [
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                  decoration: BoxDecoration(color: ratingColor, borderRadius: BorderRadius.circular(5)),
                  child: Text('★ ${i.rating.toStringAsFixed(1)}',
                      style: const TextStyle(color: Colors.white, fontSize: 11, fontWeight: FontWeight.w800)),
                ),
                const Spacer(),
                Text(i.time, style: const TextStyle(color: Colors.white, fontSize: 11, fontWeight: FontWeight.w600)),
              ]),
            ),
          ]),
        ),
        Expanded(
          flex: 9,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(10, 8, 10, 8),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Expanded(
                    child: Text(i.name,
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(color: ink, fontWeight: FontWeight.w800, fontSize: 14))),
                const SizedBox(width: 4),
                _vegMark(i.veg),
              ]),
              Text(i.category, style: TextStyle(color: ink60, fontSize: 11)),
              const Spacer(),
              Row(children: [
                Text('₹${i.price}', style: TextStyle(color: ink, fontSize: 16, fontWeight: FontWeight.w900)),
                const Spacer(),
                qty == 0
                    ? GestureDetector(
                        onTap: () => add(i, 1),
                        child: Container(
                          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                          decoration: BoxDecoration(
                              color: const Color(0x22FC8019),
                              border: Border.all(color: _orange),
                              borderRadius: BorderRadius.circular(10)),
                          child: const Text('ADD +',
                              style: TextStyle(color: _orange, fontWeight: FontWeight.w900, fontSize: 12)),
                        ),
                      )
                    : Container(
                        decoration: BoxDecoration(color: const Color(0xFF16A34A), borderRadius: BorderRadius.circular(10)),
                        child: Row(mainAxisSize: MainAxisSize.min, children: [
                          _step('−', () => add(i, -1)),
                          Text('$qty', style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w900)),
                          _step('+', () => add(i, 1)),
                        ]),
                      ),
              ]),
            ]),
          ),
        ),
      ]),
    );
  }

  Widget _step(String t, VoidCallback f, [Color? col]) => GestureDetector(
        onTap: f,
        child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
            child: Text(t, style: TextStyle(color: col ?? Colors.white, fontWeight: FontWeight.w900, fontSize: 15))),
      );

  Widget _empty() => Padding(
        padding: const EdgeInsets.all(32),
        child: Column(children: [
          const Icon(Icons.search_off, color: _orange, size: 48),
          const SizedBox(height: 8),
          Text('No dishes found', style: TextStyle(color: ink, fontSize: 17, fontWeight: FontWeight.w800)),
          Text('Try another search term or switch categories.', style: TextStyle(color: ink60)),
          const SizedBox(height: 12),
          TextButton(
              onPressed: () {
                search.clear();
                setState(() {
                  cat = 'All';
                  vegOnly = false;
                });
                _onSearch('');
              },
              child: const Text('Show all items', style: TextStyle(color: _orange))),
        ]),
      );

  Widget _cartBar() => GestureDetector(
        onTap: _openCart,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 14),
          decoration: BoxDecoration(
              color: const Color(0xFF16A34A),
              borderRadius: BorderRadius.circular(18),
              boxShadow: const [BoxShadow(color: Colors.black54, blurRadius: 16)]),
          child: Row(children: [
            Text('$count ${count == 1 ? 'Item' : 'Items'} added · ₹$total',
                style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 15)),
            const Spacer(),
            const Text('View Cart ›', style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800)),
          ]),
        ),
      );

  void _openCart() => showModalBottomSheet(
        context: context,
        backgroundColor: _card,
        isScrollControlled: true,
        shape: const RoundedRectangleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(24))),
        builder: (c) => StatefulBuilder(builder: (c, setSheet) {
          void upd(_Item i, int d) {
            add(i, d);
            setSheet(() {});
          }

          return Padding(
            padding: const EdgeInsets.fromLTRB(18, 18, 18, 24),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('Your Order', style: TextStyle(color: ink, fontSize: 19, fontWeight: FontWeight.w900)),
              const SizedBox(height: 8),
              if (cart.isEmpty) Text('Your cart is empty.', style: TextStyle(color: ink60)),
              for (final e in cart.entries.toList())
                if (known[e.key] != null)
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 6),
                    child: Row(children: [
                      _photo(known[e.key]!.name, h: 48, w: 48, r: 12),
                      const SizedBox(width: 10),
                      Expanded(
                          child: Text(known[e.key]!.name,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(color: ink, fontWeight: FontWeight.w700))),
                      _step('−', () => upd(known[e.key]!, -1), ink),
                      Text('${e.value}', style: TextStyle(color: ink)),
                      _step('+', () => upd(known[e.key]!, 1), ink),
                      SizedBox(
                          width: 56,
                          child: Text('₹${known[e.key]!.price * e.value}',
                              textAlign: TextAlign.right, style: TextStyle(color: ink))),
                    ]),
                  ),
              Divider(color: _line),
              Row(children: [
                Text('To Pay', style: TextStyle(color: ink, fontWeight: FontWeight.w900, fontSize: 16)),
                const Spacer(),
                Text('₹$total', style: const TextStyle(color: _orange, fontWeight: FontWeight.w900, fontSize: 16)),
              ]),
              const SizedBox(height: 12),
              SizedBox(
                width: double.infinity,
                height: 48,
                child: ElevatedButton(
                  style: ElevatedButton.styleFrom(
                      backgroundColor: _orange,
                      foregroundColor: Colors.black,
                      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14))),
                  onPressed: cart.isEmpty
                      ? null
                      : () {
                          setState(cart.clear);
                          Navigator.pop(c);
                          ScaffoldMessenger.of(context)
                              .showSnackBar(const SnackBar(content: Text('Order placed! Your food is being prepared.')));
                        },
                  child: const Text('Place Order', style: TextStyle(fontWeight: FontWeight.w900)),
                ),
              ),
            ]),
          );
        }),
      );
}
