"""`/api/healthcare/doctors/?lat=&lng=&ordering=distance` puts the nearest clinic first.

A doctor with no clinic coordinates has unknown distance: it must sort after
every doctor we can measure, not vanish and not crash the list.
"""

from http import HTTPStatus

import pytest
from rest_framework.test import APIClient

from docatho_backend.healthcare.test_doctor_specialty_filter import make_doctor

URL = "/api/healthcare/doctors/"
# Patient standing in central Raipur.
HERE = {"lat": "21.2514", "lng": "81.6296"}


def place(doctor, lat, lng):
    doctor.clinic_latitude = lat
    doctor.clinic_longitude = lng
    doctor.save()


@pytest.mark.django_db
def test_nearest_first_unknown_last():
    near = make_doctor("+919000000031", "Dr. Near", "Cardiologist")
    far = make_doctor("+919000000032", "Dr. Far", "Cardiologist")
    make_doctor("+919000000033", "Dr. Nowhere", "Cardiologist")
    place(near, "21.2600", "81.6300")  # ~1 km away
    place(far, "21.0974", "81.0337")  # Rajnandgaon, ~64 km away

    res = APIClient().get(URL, {**HERE, "ordering": "distance"})

    assert res.status_code == HTTPStatus.OK
    rows = res.json()["results"]
    assert [r["name"] for r in rows] == ["Dr. Near", "Dr. Far", "Dr. Nowhere"]
    assert rows[0]["distance_km"] == pytest.approx(1.0, abs=0.2)
    assert rows[1]["distance_km"] == pytest.approx(64, abs=3)
    assert rows[2]["distance_km"] is None


@pytest.mark.django_db
def test_distance_ordering_without_coordinates_is_not_an_error():
    make_doctor("+919000000034", "Dr. Any", "Cardiologist")
    res = APIClient().get(URL, {"ordering": "distance"})
    assert res.status_code == HTTPStatus.OK
    assert res.json()["results"][0]["distance_km"] is None
    bad = APIClient().get(URL, {"lat": "abc", "lng": "1"})
    assert bad.status_code == HTTPStatus.BAD_REQUEST
