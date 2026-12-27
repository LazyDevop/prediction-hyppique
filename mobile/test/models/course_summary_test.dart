import 'package:flutter_test/flutter_test.dart';

import 'package:prediction_hippique/models/course_summary.dart';

Map<String, dynamic> _json(String? heureDepart) => {
      'id': 7,
      'date': '2026-01-15',
      'heure_depart': heureDepart,
      'hippodrome': 'VINCENNES',
      'discipline': 'ATTELE',
      'finalisee': false,
      'source': 'pmu',
    };

Map<String, Object?> _map(String? heureDepart) => {
      'id': 7,
      'date': '2026-01-15T00:00:00.000',
      'heure_depart': heureDepart,
      'hippodrome': 'VINCENNES',
      'discipline': 'ATTELE',
      'finalisee': 0,
      'source': 'pmu',
    };

void main() {
  group('heure_depart : instant avec fuseau, gardé en UTC (correctif des dates de Paris)', () {
    test('fromJson refuse une heure sans fuseau', () {
      expect(() => CourseSummary.fromJson(_json('2026-01-15T13:50:00')), throwsFormatException);
    });

    test('fromCacheMap refuse une heure sans fuseau', () {
      expect(() => CourseSummary.fromCacheMap(_map('2026-01-15T13:50:00')), throwsFormatException);
      expect(() => CourseSummary.fromCacheMap(_map('2026-01-15 13:50:00')), throwsFormatException);
    });

    test('décalage +00:00 : instant UTC 13:50', () {
      final h = CourseSummary.fromJson(_json('2026-01-15T13:50:00+00:00')).heureDepart!;
      expect(h.isUtc, isTrue);
      expect(h, DateTime.utc(2026, 1, 15, 13, 50));
    });

    test('Z et décalage non nul : ramenés en UTC', () {
      expect(CourseSummary.fromJson(_json('2026-01-15T13:50:00Z')).heureDepart, DateTime.utc(2026, 1, 15, 13, 50));
      final paris = CourseSummary.fromJson(_json('2026-07-15T15:50:00+02:00')).heureDepart!;
      expect(paris.isUtc, isTrue);
      expect(paris, DateTime.utc(2026, 7, 15, 13, 50));
      expect(CourseSummary.fromCacheMap(_map('2026-01-15T14:50:00+0100')).heureDepart,
          DateTime.utc(2026, 1, 15, 13, 50));
    });

    test('absente : nulle', () {
      expect(CourseSummary.fromJson(_json(null)).heureDepart, isNull);
      expect(CourseSummary.fromCacheMap(_map(null)).heureDepart, isNull);
    });

    test('aller-retour cache : toujours UTC', () {
      final c = CourseSummary.fromJson(_json('2026-01-15T13:50:00+00:00'));
      final relu = CourseSummary.fromCacheMap(c.toCacheMap()).heureDepart!;
      expect(relu.isUtc, isTrue);
      expect(relu, DateTime.utc(2026, 1, 15, 13, 50));
    });

    test('aller-retour cache depuis un DateTime local : écrit en UTC, même instant', () {
      final local = DateTime(2026, 1, 15, 14, 50);
      final c = CourseSummary(
        id: 7,
        date: DateTime(2026, 1, 15),
        heureDepart: local,
        hippodrome: 'VINCENNES',
        discipline: 'ATTELE',
        finalisee: false,
        source: 'pmu',
      );
      final ecrit = c.toCacheMap()['heure_depart'] as String;
      expect(ecrit.endsWith('Z'), isTrue);
      final relu = CourseSummary.fromCacheMap(c.toCacheMap()).heureDepart!;
      expect(relu.isUtc, isTrue);
      expect(relu, local.toUtc());
      expect(relu.isAtSameMomentAs(local), isTrue);
    });
  });
}
