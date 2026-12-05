import pytest

from app.netcdf import DataError, parse_netcdf
from app.schema import COLUMNS


def rows(content):
    parsed = parse_netcdf(content, 'test.nc')
    return [dict(zip(COLUMNS, row)) for row in parsed.rows]


@pytest.mark.parametrize('format', ['NETCDF4', 'NETCDF3_CLASSIC'])
def test_raw_and_time_and_dimensions(make_nc, format):
    data = rows(make_nc(format=format))
    assert len(data) == 3
    assert [r['temperature_c'] for r in data] == [10, 20, 30]
    assert data[0]['float_id'] == '2900001'
    assert data[0]['profile_time'] == '2024-03-01T00:00:00Z'
    assert data[1]['pressure_dbar'] == 100
    assert data[0]['cycle_number'] == 7


def test_adjusted_values_and_qc_never_fall_back_to_raw(make_nc):
    data = rows(make_nc(mode='D', adjusted=(11, 99999, 31), adjusted_qc='114'))
    assert [r['temperature_c'] for r in data] == [11, None, None]
    assert all(r['temperature_mode'] == 'D' for r in data)


def test_qc_missing_and_rejected_values(make_nc):
    assert [r['temperature_c'] for r in rows(make_nc(temp_qc='149'))] == [10, None, None]
    assert all(r['temperature_c'] is None for r in rows(make_nc(missing_qc=True)))


def test_position_time_quality_and_longitude_normalization(make_nc):
    data = rows(make_nc(position_qc='4', time_qc='9'))
    assert data[0]['latitude'] is None
    assert data[0]['longitude'] is None
    assert data[0]['profile_time'] is None
    assert rows(make_nc(longitude=200))[0]['longitude'] == -160


def test_per_parameter_modes_and_raw_oxygen_exclusion(make_nc):
    data = rows(make_nc(oxygen=True, parameter_modes=True))
    assert data[0]['temperature_c'] == 11
    assert data[0]['salinity_psu'] == 34
    assert data[0]['oxygen_umol_kg'] == 150
    assert rows(make_nc(oxygen=True))[0]['oxygen_umol_kg'] is None


def test_invalid_file_and_expansion_limit(make_nc):
    with pytest.raises(DataError, match='not a valid NetCDF'):
        parse_netcdf(b'not a netcdf file', 'bad.nc')
    with pytest.raises(DataError, match='limit'):
        parse_netcdf(make_nc(), 'test.nc', max_rows=2)
