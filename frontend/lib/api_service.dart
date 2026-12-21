import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

class ApiException implements Exception {
  final int statusCode;
  final String message;
  ApiException(this.statusCode, this.message);
  @override
  String toString() => 'API $statusCode: $message';
}

class OutletSummary {
  final String outletId;
  final String name;
  final String area;
  final int capacity;
  final double load;
  final String status; // normal | busy | overloaded
  final double pendingWeight;
  final double forecast30;
  final double kitchenWaitMin;

  const OutletSummary({
    required this.outletId,
    required this.name,
    required this.area,
    required this.capacity,
    required this.load,
    required this.status,
    required this.pendingWeight,
    required this.forecast30,
    required this.kitchenWaitMin,
  });

  factory OutletSummary.fromJson(Map<String, dynamic> j) => OutletSummary(
        outletId: j['outlet_id'] as String,
        name: j['name'] as String,
        area: j['area'] as String,
        capacity: (j['capacity'] as num).toInt(),
        load: (j['load'] as num).toDouble(),
        status: j['status'] as String,
        pendingWeight: (j['pending_weight'] as num).toDouble(),
        forecast30: (j['forecast30'] as num).toDouble(),
        kitchenWaitMin: (j['kitchen_wait_min'] as num).toDouble(),
      );
}

class DishItem {
  final String dishId;
  final String outletId;
  final String name;
  final double priceInr;
  final double? rating;
  final String dietUsed;
  final double weight;
  final double prepMin;

  const DishItem({
    required this.dishId,
    required this.outletId,
    required this.name,
    required this.priceInr,
    required this.rating,
    required this.dietUsed,
    required this.weight,
    required this.prepMin,
  });

  factory DishItem.fromJson(Map<String, dynamic> j, {String fallbackOutlet = ''}) {
    final rawRating = j['rating'];
    return DishItem(
      dishId: j['dish_id'] as String,
      outletId: (j['outlet_id'] as String?) ?? fallbackOutlet,
      name: j['name'] as String,
      priceInr: (j['price_inr'] as num).toDouble(),
      rating: rawRating is num ? rawRating.toDouble() : null,
      dietUsed: (j['diet_used'] as String?) ?? 'unknown',
      weight: (j['weight'] as num?)?.toDouble() ?? 2.0,
      prepMin: (j['prep_min'] as num?)?.toDouble() ?? 15.0,
    );
  }
}

class SwitchDish {
  final String dishId;
  final String name;
  final double price;

  const SwitchDish({required this.dishId, required this.name, required this.price});

  factory SwitchDish.fromJson(Map<String, dynamic> j) => SwitchDish(
        dishId: j['dish_id'] as String,
        name: j['name'] as String,
        price: (j['price'] as num).toDouble(),
      );
}

class SwitchOption {
  final String outletId;
  final String name;
  final String area;
  final List<SwitchDish> dishes;
  final double similarity;
  final double price;
  final double priceDiff;
  final double rating;
  final double etaMin;
  final double savingMin;
  final double loadAfter;
  final String? incentive;
  final double score;

  const SwitchOption({
    required this.outletId,
    required this.name,
    required this.area,
    required this.dishes,
    required this.similarity,
    required this.price,
    required this.priceDiff,
    required this.rating,
    required this.etaMin,
    required this.savingMin,
    required this.loadAfter,
    required this.incentive,
    required this.score,
  });

  factory SwitchOption.fromJson(Map<String, dynamic> j) => SwitchOption(
        outletId: j['outlet_id'] as String,
        name: j['name'] as String,
        area: j['area'] as String,
        dishes: (j['dishes'] as List).map((e) => SwitchDish.fromJson(e)).toList(),
        similarity: (j['similarity'] as num).toDouble(),
        price: (j['price'] as num).toDouble(),
        priceDiff: (j['price_diff'] as num).toDouble(),
        rating: (j['rating'] as num).toDouble(),
        etaMin: (j['eta_min'] as num).toDouble(),
        savingMin: (j['saving_min'] as num).toDouble(),
        loadAfter: (j['load_after'] as num).toDouble(),
        incentive: j['incentive'] as String?,
        score: (j['score'] as num).toDouble(),
      );
}

class RecommendResult {
  final String requestId;
  final String clock;
  final String currentOutletId;
  final String currentName;
  final double currentLoad;
  final String currentStatus;
  final double currentEtaMin;
  final double currentPrice;
  final List<SwitchOption> options;
  final bool shouldSwitch;
  final String reason;

  const RecommendResult({
    required this.requestId,
    required this.clock,
    required this.currentOutletId,
    required this.currentName,
    required this.currentLoad,
    required this.currentStatus,
    required this.currentEtaMin,
    required this.currentPrice,
    required this.options,
    required this.shouldSwitch,
    required this.reason,
  });

  factory RecommendResult.fromJson(Map<String, dynamic> j) {
    final cur = j['current'] as Map<String, dynamic>;
    return RecommendResult(
      requestId: j['request_id'] as String,
      clock: j['clock'] as String,
      currentOutletId: cur['outlet_id'] as String,
      currentName: cur['name'] as String,
      currentLoad: (cur['load'] as num).toDouble(),
      currentStatus: cur['status'] as String,
      currentEtaMin: (cur['eta_min'] as num).toDouble(),
      currentPrice: (cur['price'] as num).toDouble(),
      options: (j['options'] as List).map((e) => SwitchOption.fromJson(e)).toList(),
      shouldSwitch: j['should_switch'] as bool,
      reason: (j['reason'] as String?) ?? '',
    );
  }
}

class AreaWeather {
  final String mode;
  final String area;
  final bool raining;
  final String description;
  final double? temperatureC;
  final int? rainProbNext3h;

  const AreaWeather({
    required this.mode,
    required this.area,
    required this.raining,
    required this.description,
    required this.temperatureC,
    required this.rainProbNext3h,
  });
}

const areaCoords = <String, List<double>>{
  "Aerohub": [12.99, 80.17],
  "Aerohub East Mall": [12.99, 80.17],
  "Anna Nagar": [13.085, 80.21],
  "Arekere": [13.0827, 80.2707],
  "Bhaikadai": [13.0827, 80.2707],
  "Chennai (area not given)": [13.0827, 80.2707],
  "Chromepet": [12.951, 80.141],
  "Egattur": [12.83, 80.23],
  "Guindy Kathipara Bridge": [13.007, 80.205],
  "Kancheepuram": [12.834, 79.703],
  "Karapakkam": [12.92, 80.23],
  "Keelkattalai": [12.957, 80.187],
  "Kilpauk": [13.083, 80.242],
  "Kodungaiyur": [13.137, 80.247],
  "Medavakkam": [12.92, 80.19],
  "Muthamzhil Nagar": [13.13, 80.25],
  "Nanganallur": [12.98, 80.19],
  "Navalur": [12.845, 80.226],
  "Nazarathpettai": [13.04, 80.07],
  "Nehru Nagar": [13.0827, 80.2707],
  "Nungambakkam": [13.06, 80.24],
  "Pallavaram": [12.968, 80.15],
  "Pammal": [12.97, 80.135],
  "Perambur": [13.115, 80.235],
  "Pidarithangal": [13.0827, 80.2707],
  "Poonamallee": [13.047, 80.11],
  "Porur": [13.035, 80.157],
  "Ramapuram": [13.03, 80.18],
  "Siruseri": [12.83, 80.22],
  "Sriperumbudur": [12.968, 79.946],
  "Thandalam": [13.0827, 80.2707],
  "Thirumazhisai": [13.05, 80.06],
  "Thoraipakkam": [12.94, 80.23],
  "Thyagaraya Nagar": [13.04, 80.234],
  "Tondiarpet": [13.126, 80.288],
  "Velachery": [12.98, 80.22],
};

class ApiService {
  static String defaultBaseUrl() {
    return 'https://swiggy-notch-backend.onrender.com';
  }

  String baseUrl;
  String adminApiKey;

  ApiService({String? baseUrl, this.adminApiKey = ''}) : baseUrl = baseUrl ?? defaultBaseUrl();

  Map<String, String> _headers({bool admin = false}) {
    final h = <String, String>{'Content-Type': 'application/json'};
    if (admin && adminApiKey.isNotEmpty) {
      h['X-API-Key'] = adminApiKey;
    }
    return h;
  }

  dynamic _decode(http.Response res) {
    final body = res.body.isNotEmpty ? jsonDecode(res.body) : null;
    if (res.statusCode >= 400) {
      final detail = body is Map ? (body['detail']?.toString() ?? res.body) : res.body;
      throw ApiException(res.statusCode, detail);
    }
    return body;
  }

  Future<Map<String, dynamic>> getHealth() async {
    final res = await http.get(Uri.parse('$baseUrl/health')).timeout(const Duration(seconds: 6));
    return _decode(res) as Map<String, dynamic>;
  }

  Future<List<String>> getAreas() async {
    final res = await http.get(Uri.parse('$baseUrl/areas')).timeout(const Duration(seconds: 6));
    return (_decode(res) as List).cast<String>();
  }

  Future<List<OutletSummary>> getOutlets({int limit = 30}) async {
    final res = await http
        .get(Uri.parse('$baseUrl/outlets?limit=$limit'))
        .timeout(const Duration(seconds: 8));
    return (_decode(res) as List).map((e) => OutletSummary.fromJson(e)).toList();
  }

  Future<List<DishItem>> getMenu(String outletId, {int limit = 30}) async {
    final res = await http
        .get(Uri.parse('$baseUrl/outlets/$outletId/menu?limit=$limit'))
        .timeout(const Duration(seconds: 8));
    return (_decode(res) as List)
        .map((e) => DishItem.fromJson(e, fallbackOutlet: outletId))
        .toList();
  }

  Future<List<DishItem>> searchDishes(String query, {int limit = 15}) async {
    final uri = Uri.parse('$baseUrl/dishes/search').replace(queryParameters: {
      'q': query,
      'limit': '$limit',
    });
    final res = await http.get(uri).timeout(const Duration(seconds: 8));
    return (_decode(res) as List).map((e) => DishItem.fromJson(e)).toList();
  }

  Future<AreaWeather?> getWeatherForArea(String area) async {
    Map<String, dynamic> j = {};
    String mode = 'off';
    try {
      final res = await http
          .get(Uri.parse('$baseUrl/weather/${Uri.encodeComponent(area)}'))
          .timeout(const Duration(seconds: 6));
      j = _decode(res) as Map<String, dynamic>;
      final wAll = await http.get(Uri.parse('$baseUrl/weather')).timeout(const Duration(seconds: 6));
      mode = ((_decode(wAll) as Map<String, dynamic>)['mode'] as String?) ?? 'off';
    } catch (_) {}

    double? temp = (j['temperature_c'] as num?)?.toDouble();
    String desc = (j['description'] as String?) ?? 'clear';
    bool raining = (j['raining'] as bool?) ?? false;

    // Backend has no live temperature (weather off or provider limit): ask Open-Meteo from the phone.
    if (temp == null) {
      try {
        final r = await http
            .get(Uri.parse('https://api.open-meteo.com/v1/forecast'
                '?latitude=${(areaCoords[area] ?? [13.08, 80.27])[0]}'
                '&longitude=${(areaCoords[area] ?? [13.08, 80.27])[1]}'
                '&current=temperature_2m,precipitation,weather_code'))
            .timeout(const Duration(seconds: 6));
        final cur = (jsonDecode(r.body) as Map<String, dynamic>)['current'] as Map<String, dynamic>?;
        if (cur != null) {
          temp = (cur['temperature_2m'] as num?)?.toDouble();
          final code = (cur['weather_code'] as num?)?.toInt() ?? 0;
          raining = ((cur['precipitation'] as num?) ?? 0) > 0.1 || (code >= 51 && code <= 99);
          desc = raining ? 'Rain' : (code <= 1 ? 'Clear' : code <= 3 ? 'Cloudy' : 'Fog');
          mode = 'live';
        }
      } catch (_) {}
    }

    return AreaWeather(
      mode: mode,
      area: area,
      raining: raining,
      description: desc,
      temperatureC: temp,
      rainProbNext3h: (j['rain_probability_next_3h'] as num?)?.toInt(),
    );
  }


  Future<RecommendResult> recommend({
    required String outletId,
    required List<String> dishIds,
    required String customerArea,
    String preference = 'balanced',
  }) async {
    final res = await http
        .post(
          Uri.parse('$baseUrl/recommend'),
          headers: _headers(),
          body: jsonEncode({
            'outlet_id': outletId,
            'dish_ids': dishIds,
            'customer_area': customerArea,
            'preference': preference,
          }),
        )
        .timeout(const Duration(seconds: 12));
    return RecommendResult.fromJson(_decode(res) as Map<String, dynamic>);
  }

  Future<Map<String, dynamic>> sendFeedback({
    required String requestId,
    required bool accepted,
    String? optionOutletId,
  }) async {
    final res = await http
        .post(
          Uri.parse('$baseUrl/feedback'),
          headers: _headers(),
          body: jsonEncode({
            'request_id': requestId,
            'accepted': accepted,
            'option_outlet_id': optionOutletId,
          }),
        )
        .timeout(const Duration(seconds: 10));
    return _decode(res) as Map<String, dynamic>;
  }

  Future<Map<String, dynamic>> placeOrder({
    required String outletId,
    required List<String> dishIds,
    required String customerArea,
  }) async {
    final res = await http
        .post(
          Uri.parse('$baseUrl/orders'),
          headers: _headers(),
          body: jsonEncode({
            'outlet_id': outletId,
            'dish_ids': dishIds,
            'customer_area': customerArea,
          }),
        )
        .timeout(const Duration(seconds: 10));
    return _decode(res) as Map<String, dynamic>;
  }

  Future<void> triggerLunchRush() async {
    final startRes = await http
        .post(
          Uri.parse('$baseUrl/demo/start'),
          headers: _headers(admin: true),
          body: jsonEncode({'start': '11:30', 'end': '14:30', 'spike_outlets': 8}),
        )
        .timeout(const Duration(seconds: 15));
    _decode(startRes);

    // Advance 110 minutes into lunch rush (13:20)
    for (int i = 0; i < 4; i++) {
      final advRes = await http
          .post(
            Uri.parse('$baseUrl/demo/advance'),
            headers: _headers(admin: true),
            body: jsonEncode({'minutes': 27.5}),
          )
          .timeout(const Duration(seconds: 30));
      _decode(advRes);
    }
  }
}
