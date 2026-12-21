import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'api_service.dart';

/// Bridge to the Android SwiggyMonitorService (MethodChannel + EventChannel).
class LiveMonitor extends ChangeNotifier {
  static const _ctl = MethodChannel('swiggy_monitor/control');
  static const _events = EventChannel('swiggy_monitor/events');

  bool supported = !kIsWeb && defaultTargetPlatform == TargetPlatform.android;
  bool serviceEnabled = false;
  bool monitoring = false;
  String status = 'Idle';
  Map<String, dynamic>? analysis;
  StreamSubscription? _sub;

  /// Called when a new analysis recommends switching (used to drive the Notch).
  void Function(Map<String, dynamic> analysis)? onSwitchAlert;

  Future<void> init({required String baseUrl, required String area, required String preference}) async {
    if (!supported) return;
    _sub ??= _events.receiveBroadcastStream().listen(_onEvent, onError: (e) {
      status = 'Event error: $e';
      notifyListeners();
    });
    await configure(baseUrl: baseUrl, area: area, preference: preference);
    await refresh();
  }

  Future<void> configure({String? baseUrl, String? apiKey, String? area, String? preference}) async {
    if (!supported) return;
    await _ctl.invokeMethod('configure', {
      if (baseUrl != null) 'baseUrl': baseUrl,
      if (apiKey != null) 'apiKey': apiKey,
      if (area != null) 'area': area,
      if (preference != null) 'preference': preference,
    });
  }

  Future<void> refresh() async {
    if (!supported) return;
    final s = Map<String, dynamic>.from(await _ctl.invokeMethod('getState') as Map);
    serviceEnabled = s['serviceEnabled'] == true;
    monitoring = s['monitoring'] == true;
    final last = s['lastEvent'] as String?;
    if (last != null) _onEvent(last, notify: false);
    notifyListeners();
  }

  Future<void> openSettings() => _ctl.invokeMethod('openAccessibilitySettings');

  Future<void> setEnabled(bool on) async {
    if (!supported) return;
    monitoring = await _ctl.invokeMethod('setEnabled', {'enabled': on}) == true;
    status = monitoring ? 'Monitoring – open the Swiggy app' : 'Stopped';
    notifyListeners();
  }

  void _onEvent(dynamic raw, {bool notify = true}) {
    final m = jsonDecode(raw as String) as Map<String, dynamic>;
    final data = (m['data'] as Map?)?.cast<String, dynamic>() ?? {};
    switch (m['type']) {
      case 'service':
        serviceEnabled = data['connected'] == true;
      case 'observed':
        status = 'Read ${data['restaurant']} · ${data['dishes']} dishes';
      case 'analysis':
        analysis = data;
        status = '${data['restaurant'] ?? 'Unknown'} · ${data['level']} · ${data['status']}';
        if (notify && data['switch_recommended'] == true) onSwitchAlert?.call(data);
      case 'error':
        status = 'Backend error: ${data['message']}';
      case 'stopped':
        status = 'Stopped';
    }
    if (notify) notifyListeners();
  }

  /// Turns a live analysis into the RecommendResult the Notch already understands.
  static RecommendResult toRecommendResult(Map<String, dynamic> a) {
    final alts = (a['alternatives'] as List? ?? []).cast<Map>();
    double d(Object? v) => (v as num?)?.toDouble() ?? 0;
    return RecommendResult(
      requestId: 'live-${a['at']}',
      clock: '',
      currentOutletId: '',
      currentName: a['restaurant'] as String? ?? 'Restaurant',
      currentLoad: d(a['load']),
      currentStatus: a['level'] as String? ?? '',
      currentEtaMin: d(a['eta_min']),
      currentPrice: 0,
      shouldSwitch: a['switch_recommended'] == true,
      reason: a['message'] as String? ?? '',
      options: [
        for (final o in alts)
          SwitchOption(
            outletId: o['outlet_id'] as String? ?? '',
            name: o['name'] as String? ?? '',
            area: o['area'] as String? ?? '',
            dishes: [SwitchDish(dishId: 'live', name: (o['dish'] as String?) ?? 'Similar dish', price: 0)],
            similarity: d(o['similarity']),
            price: 0,
            priceDiff: d(o['price_diff']),
            rating: d(o['rating']),
            etaMin: d(o['eta_min']),
            savingMin: d(o['saving_min']),
            loadAfter: d(o['load_after']),
            incentive: o['incentive'] as String?,
            score: 0,
          ),
      ],
    );
  }
}

final live = LiveMonitor();

/// Settings + status page for live Swiggy monitoring.
class LiveMonitorPage extends StatefulWidget {
  final String defaultBaseUrl;
  const LiveMonitorPage({super.key, required this.defaultBaseUrl});
  @override
  State<LiveMonitorPage> createState() => _LiveMonitorPageState();
}

class _LiveMonitorPageState extends State<LiveMonitorPage> with WidgetsBindingObserver {
  late final url = TextEditingController(text: widget.defaultBaseUrl);
  final key = TextEditingController();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    live.refresh();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  // Re-check permission when the user comes back from Accessibility settings.
  @override
  void didChangeAppLifecycleState(AppLifecycleState s) {
    if (s == AppLifecycleState.resumed) live.refresh();
  }

  @override
  Widget build(BuildContext context) {
    const orange = Color(0xFFFC8019);
    return Scaffold(
      appBar: AppBar(title: const Text('Live Swiggy monitor')),
      body: ListenableBuilder(
        listenable: live,
        builder: (c, _) {
          if (!live.supported) {
            return const Center(child: Text('Live monitoring works only on Android.'));
          }
          final a = live.analysis;
          final alts = (a?['alternatives'] as List?) ?? const [];
          return ListView(padding: const EdgeInsets.all(16), children: [
            ListTile(
              leading: Icon(live.serviceEnabled ? Icons.check_circle : Icons.error_outline,
                  color: live.serviceEnabled ? Colors.green : orange),
              title: Text(live.serviceEnabled ? 'Accessibility permission granted' : 'Permission needed'),
              subtitle: const Text('Reads only names, prices, ratings and veg markers from Swiggy. No screenshots.'),
              trailing: live.serviceEnabled
                  ? null
                  : TextButton(onPressed: live.openSettings, child: const Text('Grant')),
            ),
            TextField(controller: url, decoration: const InputDecoration(labelText: 'Backend URL (PC LAN IP on a real phone)')),
            TextField(controller: key, decoration: const InputDecoration(labelText: 'X-API-Key (only if MONITOR_API_KEY is set)')),
            const SizedBox(height: 12),
            SwitchListTile(
              value: live.monitoring,
              activeColor: orange,
              title: const Text('Monitor Swiggy now'),
              onChanged: !live.serviceEnabled
                  ? null
                  : (v) async {
                      await live.configure(baseUrl: url.text, apiKey: key.text);
                      await live.setEnabled(v);
                    },
            ),
            Text(live.status, style: const TextStyle(color: Colors.white70)),
            if (a != null) ...[
              const Divider(height: 32),
              Text('${a['restaurant']} · ${a['level']}',
                  style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
              Text(a['message'] as String? ?? '', style: const TextStyle(color: Colors.white60)),
              for (final o in alts.cast<Map>())
                Card(
                  child: ListTile(
                    title: Text('${o['name']} · ${o['area']}'),
                    subtitle: Text('${o['dish']} · ${(o['eta_min'] as num).round()} min · '
                        'saves ~${(o['saving_min'] as num).round()} min'),
                  ),
                ),
            ],
          ]);
        },
      ),
    );
  }
}
