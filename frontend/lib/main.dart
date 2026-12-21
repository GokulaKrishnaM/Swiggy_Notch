import 'dart:async';
import 'dart:math' as math;
import 'package:flutter/material.dart';
import 'api_service.dart';
import 'live_monitor.dart';
import 'menu_page.dart';

final navKey = GlobalKey<NavigatorState>();
final themeLight = ValueNotifier<bool>(false);
bool get isLight => themeLight.value;

void main() => runApp(const App());

const orange = Color(0xFFFC8019);
Color get bg => isLight ? const Color(0xFFF6F3F0) : const Color(0xFF1B1816);
Color get card => isLight ? Colors.white : const Color(0xFF262321);
Color get line => isLight ? const Color(0xFFE7E0DA) : const Color(0xFF3A3532);
Color get ink => isLight ? const Color(0xFF1C1917) : Colors.white;
Color get ink70 => isLight ? const Color(0xFF44403C) : Colors.white70;
Color get ink60 => isLight ? const Color(0xFF78716C) : Colors.white60;
const green = Color(0xFF4ADE80);
const red = Color(0xFFEF4444);

String dishImg(String name) => foodImg(name);

class ActiveOrderState {
  final OutletSummary outlet;
  final DishItem dish;
  final String area;
  final double etaMin;
  final double price;
  final bool switched;
  final String? fromOutletName;
  final String? orderId;
  final double? savedMin;

  const ActiveOrderState({
    required this.outlet,
    required this.dish,
    required this.area,
    required this.etaMin,
    required this.price,
    this.switched = false,
    this.fromOutletName,
    this.orderId,
    this.savedMin,
  });
}

class AppController extends ChangeNotifier {
  final ApiService api = ApiService();

  bool loading = true;
  bool rushing = false;
  String? error;

  List<String> areas = [];
  String selectedArea = 'Chromepet';
  String preference = 'balanced';
  AreaWeather? weather;

  List<OutletSummary> outlets = [];
  List<DishItem> menu = [];
  OutletSummary? currentOutlet;
  DishItem? currentDish;
  RecommendResult? latestRec;
  ActiveOrderState? activeOrder;
  String? lastOrderId;

  Future<void> init() async {
    loading = true;
    error = null;
    notifyListeners();
    try {
      areas = await api.getAreas();
      if (areas.isNotEmpty && !areas.contains(selectedArea)) {
        selectedArea = areas.first;
      }
      await _refreshData();
    } catch (e) {
      error = e.toString();
    } finally {
      loading = false;
      notifyListeners();
    }
  }

  Future<void> _refreshData() async {
    final results = await Future.wait([
      api.getOutlets(limit: 40),
      api.getWeatherForArea(selectedArea),
    ]);
    outlets = results[0] as List<OutletSummary>;
    weather = results[1] as AreaWeather?;
    if (outlets.isEmpty) {
      throw Exception('No outlets returned by backend');
    }
    currentOutlet ??= outlets.first;
    currentOutlet = outlets.firstWhere(
      (o) => o.outletId == currentOutlet!.outletId,
      orElse: () => outlets.first,
    );
    await selectOutlet(currentOutlet!, runRecommend: true);
  }

  Future<void> selectArea(String area) async {
    selectedArea = area;
    weather = await api.getWeatherForArea(area);
    await fetchRecommendation();
  }

  Future<void> selectPreference(String pref) async {
    preference = pref;
    await fetchRecommendation();
  }

  Future<void> selectOutlet(OutletSummary outlet, {bool runRecommend = true}) async {
    currentOutlet = outlet;
    menu = await api.getMenu(outlet.outletId, limit: 30);
    if (menu.isNotEmpty) {
      currentDish = menu.first;
    }
    if (runRecommend && currentDish != null) {
      await fetchRecommendation();
    } else {
      notifyListeners();
    }
  }

  Future<void> selectDish(DishItem dish) async {
    currentDish = dish;
    await fetchRecommendation();
  }

  Future<void> selectSearchResult(DishItem dish) async {
    final match = outlets.where((o) => o.outletId == dish.outletId).toList();
    if (match.isNotEmpty) {
      currentOutlet = match.first;
      menu = await api.getMenu(dish.outletId, limit: 30);
    }
    currentDish = dish;
    await fetchRecommendation();
  }

  void showLiveAlert(RecommendResult r) {
    latestRec = r;
    notifyListeners();
  }

  Future<void> fetchRecommendation() async {
    if (currentOutlet == null || currentDish == null) return;
    try {
      error = null;
      final rec = await api.recommend(
        outletId: currentOutlet!.outletId,
        dishIds: [currentDish!.dishId],
        customerArea: selectedArea,
        preference: preference,
      );
      latestRec = rec;
      activeOrder = ActiveOrderState(
        outlet: currentOutlet!,
        dish: currentDish!,
        area: selectedArea,
        etaMin: rec.currentEtaMin,
        price: rec.currentPrice,
        switched: false,
      );
    } catch (e) {
      error = e.toString();
    }
    notifyListeners();
  }

  Future<Map<String, dynamic>?> submitFeedback({
    required bool accepted,
    SwitchOption? option,
  }) async {
    final rec = latestRec;
    if (rec == null) return null;
    // Live Swiggy alerts have no backend request_id, so there is no feedback call for them.
    final res = rec.requestId.startsWith('live-') ? <String, dynamic>{} : await api.sendFeedback(
      requestId: rec.requestId,
      accepted: accepted,
      optionOutletId: accepted ? option?.outletId : null,
    );
    lastOrderId = res['order_id'] as String?;

    if (accepted && option != null && option.dishes.isNotEmpty) {
      final switchedOutlet = outlets.firstWhere(
        (o) => o.outletId == option.outletId,
        orElse: () => OutletSummary(
          outletId: option.outletId,
          name: option.name,
          area: option.area,
          capacity: 25,
          load: option.loadAfter,
          status: 'normal',
          pendingWeight: 0,
          forecast30: 0,
          kitchenWaitMin: 0,
        ),
      );
      final switchedDish = DishItem(
        dishId: option.dishes.first.dishId,
        outletId: option.outletId,
        name: option.dishes.first.name,
        priceInr: option.price,
        rating: option.rating,
        dietUsed: currentDish?.dietUsed ?? 'unknown',
        weight: currentDish?.weight ?? 2.0,
        prepMin: currentDish?.prepMin ?? 15.0,
      );
      activeOrder = ActiveOrderState(
        outlet: switchedOutlet,
        dish: switchedDish,
        area: selectedArea,
        etaMin: option.etaMin,
        price: option.price,
        switched: true,
        fromOutletName: rec.currentName,
        orderId: lastOrderId,
        savedMin: option.savingMin,
      );
    } else if (activeOrder != null) {
      activeOrder = ActiveOrderState(
        outlet: activeOrder!.outlet,
        dish: activeOrder!.dish,
        area: selectedArea,
        etaMin: activeOrder!.etaMin,
        price: activeOrder!.price,
        switched: false,
        orderId: lastOrderId,
      );
    }
    outlets = await api.getOutlets(limit: 40);
    notifyListeners();
    return res;
  }

  Future<Map<String, dynamic>> placeDirectOrder() async {
    final ord = activeOrder!;
    final res = await api.placeOrder(
      outletId: ord.outlet.outletId,
      dishIds: [ord.dish.dishId],
      customerArea: selectedArea,
    );
    lastOrderId = res['order_id'] as String?;
    outlets = await api.getOutlets(limit: 40);
    notifyListeners();
    return res;
  }

  Future<void> simulateRush() async {
    rushing = true;
    error = null;
    notifyListeners();
    try {
      await api.triggerLunchRush();
      outlets = await api.getOutlets(limit: 40);
      if (outlets.isNotEmpty) {
        currentOutlet = outlets.first; // highest load outlet
        await selectOutlet(currentOutlet!, runRecommend: true);
      }
    } catch (e) {
      error = e.toString();
    } finally {
      rushing = false;
      notifyListeners();
    }
  }
}

final ctrl = AppController();

Widget img(String url, {double? w, double? h, double r = 0}) => ClipRRect(
      borderRadius: BorderRadius.circular(r),
      child: Image.network(url,
          width: w,
          height: h,
          fit: BoxFit.cover,
          errorBuilder: (_, __, ___) => Container(
                width: w,
                height: h,
                decoration: const BoxDecoration(
                    gradient: LinearGradient(colors: [Color(0xFFFFA040), Color(0xFF8A3A10)])),
                child: const Icon(Icons.rice_bowl, color: Colors.white),
              )),
    );

Widget box(Widget c, {EdgeInsets p = const EdgeInsets.all(14)}) => Container(
    padding: p,
    decoration: BoxDecoration(
        color: card, borderRadius: BorderRadius.circular(16), border: Border.all(color: line)),
    child: c);

Widget chip(String t, Color c, {IconData? i, Color? fg}) => _chip(t, c, i, fg ?? (c.computeLuminance() > 0.45 ? Colors.black87 : Colors.white));
Widget _chip(String t, Color c, IconData? i, Color fg) => Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(color: c, borderRadius: BorderRadius.circular(20)),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        if (i != null) ...[Icon(i, size: 13, color: fg), const SizedBox(width: 4)],
        Text(t, style: TextStyle(color: fg, fontSize: 12, fontWeight: FontWeight.w700)),
      ]),
    );

ButtonStyle get btn => ElevatedButton.styleFrom(
    backgroundColor: orange,
    foregroundColor: Colors.black,
    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)));

TextStyle get dim => TextStyle(color: ink60, fontSize: 12);

class App extends StatefulWidget {
  const App({super.key});
  @override
  State<App> createState() => _AppState();
}

class _AppState extends State<App> {
  @override
  void initState() {
    super.initState();
    ctrl.init().then((_) => live.init(
        baseUrl: ctrl.api.baseUrl, area: ctrl.selectedArea, preference: ctrl.preference));
    live.onSwitchAlert = (a) {
      ctrl.showLiveAlert(LiveMonitor.toRecommendResult(a)); // the Notch picks up the new alert
    };
  }

  @override
  Widget build(BuildContext context) => ValueListenableBuilder<bool>(
        valueListenable: themeLight,
        builder: (_, light, __) => MaterialApp(
          key: ValueKey(light),
          debugShowCheckedModeBanner: false,
          theme: (light ? ThemeData.light() : ThemeData.dark()).copyWith(
            scaffoldBackgroundColor: bg,
            colorScheme: (light ? const ColorScheme.light() : const ColorScheme.dark())
                .copyWith(primary: orange, secondary: orange),
          ),
          builder: (c, child) => Stack(children: [child!, const Notch()]),
          home: const Home(),
        ),
      );
}

class Home extends StatelessWidget {
  const Home({super.key});

  Color _statusColor(String status) => switch (status) {
        'overloaded' => red,
        'busy' => orange,
        _ => const Color(0xFF1E7B34),
      };

  void _openServerConfig(BuildContext context) {
    final urlCtrl = TextEditingController(text: ctrl.api.baseUrl);
    final keyCtrl = TextEditingController(text: ctrl.api.adminApiKey);
    showDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: card,
        title: const Text('Backend Connection'),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          TextField(
            controller: urlCtrl,
            decoration: const InputDecoration(
                labelText: 'FastAPI URL', hintText: 'http://127.0.0.1:8001'),
          ),
          const SizedBox(height: 10),
          TextField(
            controller: keyCtrl,
            decoration: const InputDecoration(labelText: 'Admin API Key (optional)'),
          ),
        ]),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Cancel')),
          ElevatedButton(
            style: btn,
            onPressed: () {
              ctrl.api.baseUrl = urlCtrl.text.trim();
              ctrl.api.adminApiKey = keyCtrl.text.trim();
              Navigator.pop(ctx);
              ctrl.init();
            },
            child: const Text('Reconnect'),
          ),
        ],
      ),
    );
  }

  void _openSearch(BuildContext context) {
    final qCtrl = TextEditingController();
    List<DishItem> results = [];
    bool searching = false;
    showModalBottomSheet(
      context: context,
      backgroundColor: bg,
      isScrollControlled: true,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setModalState) => Padding(
          padding: EdgeInsets.fromLTRB(16, 16, 16, MediaQuery.of(ctx).viewInsets.bottom + 16),
          child: SizedBox(
            height: 420,
            child: Column(children: [
              TextField(
                controller: qCtrl,
                autofocus: true,
                decoration: InputDecoration(
                  hintText: 'Search dishes (e.g. Biryani, Dosa, Chicken)...',
                  suffixIcon: IconButton(
                    icon: const Icon(Icons.search, color: orange),
                    onPressed: () async {
                      final q = qCtrl.text.trim();
                      if (q.isEmpty) return;
                      setModalState(() => searching = true);
                      try {
                        final res = await ctrl.api.searchDishes(q);
                        setModalState(() {
                          results = res;
                          searching = false;
                        });
                      } catch (_) {
                        setModalState(() => searching = false);
                      }
                    },
                  ),
                ),
                onSubmitted: (val) async {
                  if (val.trim().isEmpty) return;
                  setModalState(() => searching = true);
                  try {
                    final res = await ctrl.api.searchDishes(val.trim());
                    setModalState(() {
                      results = res;
                      searching = false;
                    });
                  } catch (_) {
                    setModalState(() => searching = false);
                  }
                },
              ),
              const SizedBox(height: 12),
              if (searching) const LinearProgressIndicator(color: orange),
              Expanded(
                child: ListView.builder(
                  itemCount: results.length,
                  itemBuilder: (_, i) {
                    final d = results[i];
                    return ListTile(
                      contentPadding: const EdgeInsets.symmetric(horizontal: 4, vertical: 4),
                      leading: img(dishImg(d.name), w: 56, h: 56, r: 12),
                      title: Text(d.name,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(fontWeight: FontWeight.w700)),
                      subtitle: Text(
                          '${d.dietUsed == 'veg' ? '🟢 Veg' : '🔴 Non-veg'}'
                          '${d.rating != null ? ' · ★ ${d.rating!.toStringAsFixed(1)}' : ''}',
                          style: dim),
                      trailing: Text('₹${d.priceInr.round()}',
                          style: const TextStyle(color: orange, fontWeight: FontWeight.w700)),
                      onTap: () {
                        Navigator.pop(ctx);
                        ctrl.selectSearchResult(d);
                      },
                    );
                  },
                ),
              ),
            ]),
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        body: SafeArea(
          child: AnimatedBuilder(
            animation: ctrl,
            builder: (c, _) {
              if (ctrl.loading) {
                return const Center(child: CircularProgressIndicator(color: orange));
              }
              if (ctrl.error != null && ctrl.activeOrder == null) {
                return Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Column(mainAxisSize: MainAxisSize.min, children: [
                      const Icon(Icons.cloud_off, color: orange, size: 44),
                      const SizedBox(height: 12),
                      Text('Cannot reach backend at ${ctrl.api.baseUrl}',
                          textAlign: TextAlign.center,
                          style: const TextStyle(fontWeight: FontWeight.w700)),
                      const SizedBox(height: 6),
                      Text(ctrl.error!, textAlign: TextAlign.center, style: dim),
                      const SizedBox(height: 16),
                      Row(mainAxisSize: MainAxisSize.min, children: [
                        ElevatedButton(style: btn, onPressed: ctrl.init, child: const Text('Retry')),
                        const SizedBox(width: 10),
                        OutlinedButton(
                            onPressed: () => _openServerConfig(c),
                            child: const Text('Change URL')),
                      ]),
                    ]),
                  ),
                );
              }

              final ord = ctrl.activeOrder;
              final w = ctrl.weather;
              final weatherLabel = w == null
                  ? 'Weather: off'
                  : w.raining
                      ? '🌧️ ${w.description} (${w.temperatureC?.toStringAsFixed(1) ?? '--'}°C)'
                      : '${w.description} · ${w.temperatureC?.toStringAsFixed(1) ?? '--'}°C';

              return ListView(
                padding: const EdgeInsets.fromLTRB(16, 56, 16, 20),
                children: [
                  Row(children: [
                    const Expanded(
                        child: Text('Swiggy',
                            style:
                                TextStyle(color: orange, fontSize: 24, fontWeight: FontWeight.w800))),
                    GestureDetector(
                      onTap: ctrl.rushing ? null : ctrl.simulateRush,
                      child: chip(
                        ctrl.rushing ? 'Simulating...' : '⚡ Lunch Rush',
                        ctrl.rushing ? line : const Color(0xFF9A3412),
                        fg: Colors.white,
                      ),
                    ),
                    const SizedBox(width: 8),
                    IconButton(
                      visualDensity: VisualDensity.compact,
                      icon: Icon(isLight ? Icons.dark_mode_outlined : Icons.light_mode_outlined, color: ink70),
                      onPressed: () => themeLight.value = !themeLight.value,
                    ),
                    PopupMenuButton<String>(
                      icon: Icon(Icons.more_vert, color: ink70),
                      color: card,
                      onSelected: (v) {
                        if (v == 'menu') {
                          Navigator.push(c, MaterialPageRoute(builder: (_) => const MenuPage()));
                        } else if (v == 'live') {
                          Navigator.push(c,
                              MaterialPageRoute(builder: (_) => LiveMonitorPage(defaultBaseUrl: ctrl.api.baseUrl)));
                        } else {
                          _openServerConfig(c);
                        }
                      },
                      itemBuilder: (_) => [
                        PopupMenuItem(value: 'menu', child: Row(children: [const Icon(Icons.restaurant_menu, color: orange), const SizedBox(width: 10), Text('Food menu', style: TextStyle(color: ink))])),
                        if (live.supported)
                          PopupMenuItem(value: 'live', child: Row(children: [const Icon(Icons.radar, color: orange), const SizedBox(width: 10), Text('Live Swiggy monitor', style: TextStyle(color: ink))])),
                        PopupMenuItem(value: 'url', child: Row(children: [const Icon(Icons.settings_ethernet, color: orange), const SizedBox(width: 10), Text('Backend URL', style: TextStyle(color: ink))])),
                      ],
                    ),
                  ]),
                  const SizedBox(height: 10),
                  box(
                    Row(children: [
                      const Icon(Icons.location_on_outlined, color: orange),
                      const SizedBox(width: 10),
                      Expanded(
                        child: DropdownButtonHideUnderline(
                          child: DropdownButton<String>(
                            value: ctrl.selectedArea,
                            isExpanded: true,
                            dropdownColor: card,
                            items: ctrl.areas
                                .map((a) => DropdownMenuItem(
                                    value: a,
                                    child: Text(a,
                                        style: const TextStyle(fontWeight: FontWeight.w700))))
                                .toList(),
                            onChanged: (v) {
                              if (v != null) ctrl.selectArea(v);
                            },
                          ),
                        ),
                      ),
                      const SizedBox(width: 8),
                      chip(weatherLabel, w?.raining == true ? const Color(0xFF1D4ED8) : line),
                    ]),
                    p: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
                  ),
                  const SizedBox(height: 10),
                  GestureDetector(
                    onTap: () => _openSearch(c),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                      decoration:
                          BoxDecoration(color: card, borderRadius: BorderRadius.circular(30)),
                      child: Row(children: [
                        Icon(Icons.search, color: ink60),
                        const SizedBox(width: 10),
                        Expanded(
                          child: Text(ord?.dish.name ?? 'Search dishes...',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(fontWeight: FontWeight.w600)),
                        ),
                        chip('Dish Search', line, fg: ink70),
                      ]),
                    ),
                  ),
                  const SizedBox(height: 12),
                  // Outlet & Preference selectors
                  Row(children: [
                    Expanded(
                      child: box(
                        DropdownButtonHideUnderline(
                          child: DropdownButton<String>(
                            value: ctrl.currentOutlet?.outletId,
                            isExpanded: true,
                            dropdownColor: card,
                            items: ctrl.outlets
                                .map((o) => DropdownMenuItem(
                                      value: o.outletId,
                                      child: Text('${o.name} (${o.status})',
                                          maxLines: 1, overflow: TextOverflow.ellipsis),
                                    ))
                                .toList(),
                            onChanged: (id) {
                              if (id == null) return;
                              final picked = ctrl.outlets.firstWhere((o) => o.outletId == id);
                              ctrl.selectOutlet(picked);
                            },
                          ),
                        ),
                        p: const EdgeInsets.symmetric(horizontal: 12, vertical: 2),
                      ),
                    ),
                    const SizedBox(width: 8),
                    box(
                      DropdownButtonHideUnderline(
                        child: DropdownButton<String>(
                          value: ctrl.preference,
                          dropdownColor: card,
                          items: const ['balanced', 'speed', 'price', 'quality']
                              .map((p) => DropdownMenuItem(value: p, child: Text(p)))
                              .toList(),
                          onChanged: (p) {
                            if (p != null) ctrl.selectPreference(p);
                          },
                        ),
                      ),
                      p: const EdgeInsets.symmetric(horizontal: 12, vertical: 2),
                    ),
                  ]),
                  if (ord != null) ...[
                    const SizedBox(height: 14),
                    Container(
                      clipBehavior: Clip.antiAlias,
                      decoration: BoxDecoration(
                          color: card,
                          borderRadius: BorderRadius.circular(18),
                          border: Border.all(color: line)),
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Stack(children: [
                          img(dishImg(ord.dish.name), h: 180, w: double.infinity),
                          Positioned(
                              left: 10,
                              top: 10,
                              child: chip('${ord.etaMin.round()} min', Colors.black87,
                                  i: Icons.schedule)),
                          Positioned(
                              right: 10,
                              top: 10,
                              child: chip(
                                  '${ord.outlet.status.toUpperCase()} · L=${ord.outlet.load}',
                                  _statusColor(ord.outlet.status))),
                        ]),
                        Padding(
                          padding: const EdgeInsets.all(16),
                          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                            Text(ord.outlet.name,
                                style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w700)),
                            Text('${ord.outlet.area} · ${ord.dish.dietUsed}', style: dim),
                            Divider(color: line, height: 22),
                            if (ctrl.menu.length > 1)
                              DropdownButtonHideUnderline(
                                child: DropdownButton<String>(
                                  value: ctrl.menu.any((m) => m.dishId == ord.dish.dishId)
                                      ? ord.dish.dishId
                                      : null,
                                  isExpanded: true,
                                  dropdownColor: card,
                                  hint: Text(ord.dish.name,
                                      style: const TextStyle(
                                          fontSize: 17, fontWeight: FontWeight.w700)),
                                  items: ctrl.menu
                                      .map((d) => DropdownMenuItem(
                                          value: d.dishId,
                                          child: Text('${d.name} (₹${d.priceInr.round()})',
                                              maxLines: 1, overflow: TextOverflow.ellipsis)))
                                      .toList(),
                                  onChanged: (did) {
                                    if (did == null) return;
                                    final d = ctrl.menu.firstWhere((m) => m.dishId == did);
                                    ctrl.selectDish(d);
                                  },
                                ),
                              ),
                            Row(children: [
                              Expanded(
                                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                                  Text(ord.dish.name,
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(
                                          fontSize: 17, fontWeight: FontWeight.w700)),
                                  Text('Prep ${ord.dish.prepMin.round()} min · ${ord.dish.dietUsed}',
                                      style: dim),
                                ]),
                              ),
                              Text('₹${ord.price.round()}',
                                  style: const TextStyle(
                                      color: orange, fontSize: 22, fontWeight: FontWeight.w800)),
                            ]),
                          ]),
                        ),
                      ]),
                    ),
                    const SizedBox(height: 14),
                    box(Row(children: [
                      Icon(
                          ord.switched
                              ? Icons.bolt
                              : (ctrl.latestRec?.shouldSwitch == true
                                  ? Icons.warning_amber_rounded
                                  : Icons.check_circle_outline),
                          color: ord.switched
                              ? green
                              : (ctrl.latestRec?.shouldSwitch == true ? orange : green)),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                          Text(
                              ord.switched
                                  ? 'Switched to ${ord.outlet.name}'
                                  : (ctrl.latestRec?.shouldSwitch == true
                                      ? 'Kitchen Overloaded · Faster Options Ready'
                                      : 'Standard Delivery Active'),
                              style: const TextStyle(fontWeight: FontWeight.w700)),
                          Text('Estimated delivery in ${ord.etaMin.round()} min', style: dim),
                        ]),
                      ),
                      ElevatedButton(
                        style: btn,
                        onPressed: () =>
                            Navigator.push(c, MaterialPageRoute(builder: (_) => const Checkout())),
                        child: const Text('View Cart'),
                      ),
                    ])),
                  ],
                ],
              );
            },
          ),
        ),
      );
}

class Checkout extends StatelessWidget {
  const Checkout({super.key});
  @override
  Widget build(BuildContext context) {
    Widget row(String a, String b, {bool bold = false}) => Padding(
          padding: const EdgeInsets.symmetric(vertical: 4),
          child: Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
            Text(a,
                style: TextStyle(
                    color: bold ? ink : ink70,
                    fontWeight: bold ? FontWeight.w700 : null)),
            Text(b,
                style: bold
                    ? const TextStyle(color: orange, fontSize: 18, fontWeight: FontWeight.w800)
                    : null),
          ]),
        );
    return Scaffold(
      body: SafeArea(
        child: AnimatedBuilder(
          animation: ctrl,
          builder: (c, _) {
            final ord = ctrl.activeOrder;
            if (ord == null) {
              return const Center(child: Text('No active order'));
            }
            final itemPrice = ord.price.round();
            final total = itemPrice + 40;
            return ListView(
              padding: const EdgeInsets.fromLTRB(16, 56, 16, 16),
              children: [
                Row(children: [
                  IconButton(icon: const Icon(Icons.arrow_back), onPressed: () => Navigator.pop(c)),
                  const Text('Checkout', style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
                ]),
                if (ord.switched)
                  Container(
                    margin: const EdgeInsets.only(bottom: 12),
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                        color: const Color(0x264ADE80), borderRadius: BorderRadius.circular(12)),
                    child: Row(children: [
                      const Icon(Icons.check_circle, color: green, size: 18),
                      const SizedBox(width: 8),
                      Expanded(
                          child: Text(
                              'Switched to ${ord.outlet.name} · ETA ${ord.etaMin.round()} min'
                              '${ord.savedMin != null ? ' (saved ${ord.savedMin!.round()} min)' : ''}',
                              style: const TextStyle(color: green))),
                    ]),
                  ),
                box(Row(children: [
                  img(dishImg(ord.dish.name), w: 56, h: 56, r: 10),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text(ord.outlet.name,
                          style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
                      Text(ord.dish.name, maxLines: 1, overflow: TextOverflow.ellipsis),
                      Text('Delivery: ${ord.etaMin.round()} min', style: dim),
                    ]),
                  ),
                  Text('₹$itemPrice', style: const TextStyle(fontWeight: FontWeight.w700)),
                ])),
                const SizedBox(height: 12),
                box(Column(children: [
                  row('Item total', '₹$itemPrice'),
                  row('Delivery partner fee', '₹25'),
                  row('Government taxes & charges', '₹15'),
                  Divider(color: line),
                  row('To Pay', '₹$total', bold: true),
                ])),
                const SizedBox(height: 12),
                box(Row(children: [
                  const Icon(Icons.location_on_outlined, color: orange),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text('Delivery to ${ord.area}',
                          style: const TextStyle(fontWeight: FontWeight.w700)),
                      Text(
                          ctrl.weather?.raining == true
                              ? 'Rainy conditions factored into ETA'
                              : 'Live backend ETA & load simulation',
                          style: dim),
                    ]),
                  ),
                ])),
                const SizedBox(height: 20),
                SizedBox(
                  height: 50,
                  child: ElevatedButton(
                    style: btn,
                    onPressed: () async {
                      try {
                        if (ord.orderId != null) {
                          ScaffoldMessenger.of(c).showSnackBar(SnackBar(
                              content: Text('Order ${ord.orderId} already placed via switch · ₹$total')));
                          return;
                        }
                        final res = await ctrl.placeDirectOrder();
                        if (c.mounted) {
                          ScaffoldMessenger.of(c).showSnackBar(SnackBar(
                              content: Text(
                                  'Order ${res['order_id']} placed · ETA ${(res['eta_min'] as num).round()} min · ₹$total')));
                        }
                      } catch (e) {
                        if (c.mounted) {
                          ScaffoldMessenger.of(c)
                              .showSnackBar(SnackBar(content: Text('Order failed: $e')));
                        }
                      }
                    },
                    child: Text(
                        ord.orderId != null
                            ? 'Confirmed (${ord.orderId}) · ₹$total'
                            : 'Place Order · ₹$total',
                        style: const TextStyle(fontWeight: FontWeight.w700)),
                  ),
                ),
              ],
            );
          },
        ),
      ),
    );
  }
}

enum S { idle, alert, open, confirm, done, eta, wait }

class Notch extends StatefulWidget {
  const Notch({super.key});
  @override
  State<Notch> createState() => _NotchState();
}

class _NotchState extends State<Notch> {
  S s = S.idle;
  SwitchOption? pick;
  bool more = false;
  bool submitting = false;
  String? lastSeenRequestId;
  Timer? t;

  @override
  void initState() {
    super.initState();
    ctrl.addListener(_onCtrlChanged);
  }

  @override
  void dispose() {
    ctrl.removeListener(_onCtrlChanged);
    t?.cancel();
    super.dispose();
  }

  void _onCtrlChanged() {
    final rec = ctrl.latestRec;
    if (rec == null || rec.requestId == lastSeenRequestId) return;
    lastSeenRequestId = rec.requestId;
    t?.cancel();
    more = false;
    if (rec.shouldSwitch && rec.options.isNotEmpty) {
      pick = rec.options.first;
      go(S.alert);
    } else {
      go(S.eta);
    }
  }

  void go(S n) {
    if (mounted) setState(() => s = n);
  }

  Future<void> confirm() async {
    if (pick == null || submitting) return;
    setState(() => submitting = true);
    try {
      await ctrl.submitFeedback(accepted: true, option: pick);
      go(S.done);
      t?.cancel();
      t = Timer(const Duration(seconds: 3), () => go(S.eta));
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Switch error: $e')));
      }
    } finally {
      if (mounted) setState(() => submitting = false);
    }
  }

  Future<void> keepOriginal() async {
    if (submitting) return;
    setState(() => submitting = true);
    try {
      await ctrl.submitFeedback(accepted: false);
      go(S.wait);
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Error: $e')));
      }
    } finally {
      if (mounted) setState(() => submitting = false);
    }
  }

  bool get big => s == S.open || s == S.confirm;

  double get target => switch (s) {
        S.idle => 120,
        S.alert => 310,
        S.eta => 210,
        S.wait => 240,
        S.done => 300,
        _ => 360,
      };

  Widget pill(IconData i, Color c, String text) =>
      Row(mainAxisAlignment: MainAxisAlignment.center, children: [
        Icon(i, color: c, size: 18),
        const SizedBox(width: 6),
        Flexible(child: Text(text, maxLines: 1, overflow: TextOverflow.ellipsis)),
      ]);

  Widget option(SwitchOption o) {
    final dishName = o.dishes.isNotEmpty ? o.dishes.first.name : 'Similar Dish';
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.all(8),
      decoration: BoxDecoration(color: const Color(0xFF262321), borderRadius: BorderRadius.circular(14)),
      child: Row(children: [
        img(dishImg(dishName), w: 54, h: 54, r: 10),
        const SizedBox(width: 10),
        Expanded(
          child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(o.name,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(fontWeight: FontWeight.w700)),
                Text('${o.rating} ★ · ${o.area} · ${o.etaMin.round()} min',
                    maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Colors.white60, fontSize: 12)),
                Text(
                    'Saves ${o.savingMin.round()} min · ₹${o.price.round()}'
                    '${o.incentive != null ? ' · ${o.incentive}' : ''}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                        color: green, fontSize: 12, fontWeight: FontWeight.w600)),
              ]),
        ),
        GestureDetector(
          onTap: () {
            pick = o;
            go(S.confirm);
          },
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
            decoration: BoxDecoration(color: orange, borderRadius: BorderRadius.circular(20)),
            child: const Text('Switch',
                style: TextStyle(color: Colors.black, fontWeight: FontWeight.w700)),
          ),
        ),
      ]),
    );
  }

  Widget body() {
    final rec = ctrl.latestRec;
    final alts = rec?.options ?? const <SwitchOption>[];
    final ord = ctrl.activeOrder;

    switch (s) {
      case S.idle:
        return Row(mainAxisAlignment: MainAxisAlignment.center, children: [
          Container(
              width: 10,
              height: 10,
              decoration: const BoxDecoration(color: orange, shape: BoxShape.circle)),
        ]);
      case S.alert:
        final save = alts.isNotEmpty ? alts.first.savingMin.round() : 0;
        return Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
          Flexible(
              child: Text('🔥 Kitchen busy · save $save min',
                  maxLines: 1, overflow: TextOverflow.ellipsis)),
          const SizedBox(width: 8),
          Flexible(
              child: Text('${rec?.currentEtaMin.round() ?? '--'} min',
                  maxLines: 1, style: const TextStyle(color: Colors.white60))),
        ]);
      case S.open:
        return ConstrainedBox(
          constraints: BoxConstraints(maxHeight: MediaQuery.of(context).size.height * 0.7),
          child: SingleChildScrollView(
            child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(children: [
                    img(dishImg(ord?.dish.name ?? ''), w: 40, h: 40, r: 10),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text('${rec?.currentName ?? 'Restaurant'} is overloaded',
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700)),
                        Text(
                            'ETA ${rec?.currentEtaMin.round() ?? '--'} min · similar faster picks nearby',
                            style: const TextStyle(color: Colors.white60, fontSize: 12)),
                      ]),
                    ),
                  ]),
                  const SizedBox(height: 12),
                  const Text('TOP FASTER PICKS',
                      style: TextStyle(color: orange, fontSize: 11, fontWeight: FontWeight.w800)),
                  const SizedBox(height: 8),
                  for (final o in alts.take(3)) option(o),
                  if (more) ...[
                    const Text('MORE RECOMMENDATIONS',
                        style: TextStyle(
                            color: Colors.white54, fontSize: 11, fontWeight: FontWeight.w800)),
                    const SizedBox(height: 8),
                    for (final o in alts.skip(3)) option(o),
                  ],
                  Row(children: [
                    if (!more && alts.length > 3)
                      Expanded(
                        child: TextButton(
                          onPressed: () => setState(() => more = true),
                          child: Text('Load more (${alts.length - 3})',
                              style: const TextStyle(color: orange)),
                        ),
                      ),
                    Expanded(
                      child: TextButton(
                        onPressed: submitting ? null : keepOriginal,
                        child: const Text('Keep original',
                            style: TextStyle(color: Colors.white70)),
                      ),
                    ),
                  ]),
                ]),
          ),
        );
      case S.confirm:
        final p = pick!;
        final dishName = p.dishes.isNotEmpty ? p.dishes.first.name : 'Similar Dish';
        return Column(mainAxisSize: MainAxisSize.min, children: [
          Row(children: [
            img(dishImg(dishName), w: 56, h: 56, r: 12),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('Switch to ${p.name}?',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700)),
                Text(dishName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Colors.white60, fontSize: 12)),
                Text('₹${p.price.round()} · ETA ${p.etaMin.round()} min (saves ${p.savingMin.round()}m)',
                    style: const TextStyle(color: green, fontSize: 12)),
              ]),
            ),
          ]),
          const SizedBox(height: 12),
          Row(children: [
            Expanded(
              child: OutlinedButton(
                style: OutlinedButton.styleFrom(foregroundColor: Colors.white),
                onPressed: submitting ? null : () => go(S.open),
                child: const Text('Cancel'),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
                child: ElevatedButton(
                    style: btn,
                    onPressed: submitting ? null : confirm,
                    child: Text(submitting ? 'Confirming...' : 'Confirm & Switch'))),
          ]),
        ]);
      case S.done:
        return pill(Icons.check_circle, green, 'Switched to ${pick?.name ?? 'alternative'}');
      case S.eta:
        return pill(Icons.schedule, orange, 'ETA ${ord?.etaMin.round() ?? '--'} min');
      case S.wait:
        return pill(Icons.hourglass_bottom, Colors.white70,
            'Waiting · ${rec?.currentEtaMin.round() ?? '--'} min');
    }
  }

  @override
  Widget build(BuildContext context) {
    final maxW = MediaQuery.of(context).size.width - 24;
    const d = Duration(milliseconds: 300);
    return Stack(children: [
      if (big)
        Positioned.fill(
          child: GestureDetector(
              onTap: () => go(S.alert), child: Container(color: Colors.black54)),
        ),
      Align(
        alignment: Alignment.topCenter,
        child: SafeArea(
          child: Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Material(
              color: Colors.transparent,
              child: DefaultTextStyle(
                style: const TextStyle(
                    color: Colors.white, fontSize: 13, decoration: TextDecoration.none),
                child: GestureDetector(
                  onTap: s == S.alert ? () => go(S.open) : null,
                  child: AnimatedContainer(
                    duration: d,
                    curve: Curves.easeOutCubic,
                    width: math.min(target, maxW),
                    padding: EdgeInsets.symmetric(horizontal: big ? 12 : 16, vertical: big ? 14 : 10),
                    decoration: BoxDecoration(
                      color: Colors.black,
                      borderRadius: BorderRadius.circular(28),
                      boxShadow: const [BoxShadow(color: Colors.black54, blurRadius: 16)],
                    ),
                    child: AnimatedSize(
                      duration: d,
                      curve: Curves.easeOutCubic,
                      alignment: Alignment.topCenter,
                      child: AnimatedSwitcher(
                        duration: d,
                        child: KeyedSubtree(key: ValueKey(s), child: body()),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    ]);
  }
}
