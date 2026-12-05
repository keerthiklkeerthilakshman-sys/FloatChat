"""Read uploaded bytes without creating a filesystem file.

netCDF/HDF5 access is serialized because their C libraries are not thread safe.
Only Argo profile files with N_PROF/N_LEVELS are accepted, not arbitrary grids.
"""
import hashlib
import threading
from dataclasses import dataclass

import netCDF4
import numpy as np

from .schema import COLUMNS

NETCDF_LOCK = threading.Lock()
GOOD_QC = {'1', '2'}
PARAMETERS = [('PRES', 'pressure_dbar', 'pressure'), ('TEMP', 'temperature_c', 'temperature'),
              ('PSAL', 'salinity_psu', 'salinity'), ('DOXY', 'oxygen_umol_kg', 'oxygen')]


class DataError(ValueError):
    pass


@dataclass
class ParsedData:
    rows: list[tuple]
    sha256: str
    filename: str
    warnings: list[str]
    profiles: int


def text_value(value):
    arr = np.ma.asarray(value)
    if arr.dtype.kind == 'S':
        return arr.filled(b'').tobytes().decode('utf-8', errors='replace').strip('\x00 ')
    if arr.dtype.kind == 'U':
        return ''.join(arr.filled('').flatten()).strip('\x00 ')
    if np.ma.is_masked(value):
        return ''
    return str(value).strip()


def number(value):
    if np.ma.is_masked(value):
        return None
    try:
        value = float(value)
        return value if np.isfinite(value) and abs(value) < 1e20 else None
    except (TypeError, ValueError):
        return None


def parse_netcdf(content: bytes, filename: str, max_rows=500_000) -> ParsedData:
    if not (content.startswith(b'CDF') or content.startswith(b'\x89HDF\r\n\x1a\n')):
        raise DataError('This is not a valid NetCDF file. Upload an Argo profile .nc file.')
    sha = hashlib.sha256(content).hexdigest()
    with NETCDF_LOCK:
        try:
            with netCDF4.Dataset('in-memory.nc', mode='r', memory=content) as ds:
                return _parse(ds, filename, sha, max_rows)
        except DataError:
            raise
        except (OSError, RuntimeError, ValueError, IndexError, KeyError, OverflowError) as exc:
            raise DataError('The NetCDF file could not be read as an Argo profile. Check its dimensions and variables.') from exc


def _parse(ds, filename, sha, max_rows):
    if 'N_PROF' not in ds.dimensions or 'N_LEVELS' not in ds.dimensions:
        raise DataError('Expected an Argo profile file with N_PROF and N_LEVELS dimensions. Trajectory, metadata and gridded files are not supported.')
    nprof, nlevels = len(ds.dimensions['N_PROF']), len(ds.dimensions['N_LEVELS'])
    if not nprof or not nlevels or nprof * nlevels > max_rows:
        raise DataError(f'This file has {nprof * nlevels:,} profile-level cells. The limit is {max_rows:,}; use a smaller profile file.')
    for name in ('LATITUDE', 'LONGITUDE', 'JULD', 'PRES'):
        if name not in ds.variables:
            raise DataError(f'Required Argo variable {name} is missing.')
    if not any(p in ds.variables or p + '_ADJUSTED' in ds.variables for p in ('TEMP', 'PSAL', 'DOXY')):
        raise DataError('This file contains no temperature, salinity or oxygen measurements.')
    warnings = []

    def read(name):
        var = ds.variables.get(name)
        if var is None:
            return None
        # Bound decompressed arrays, including string metadata.
        if var.size > max(max_rows * 4, 100_000):
            raise DataError(f'Variable {name} exceeds the safe expanded-size limit.')
        return var[:]

    cache = {}

    def value(name, p, level=None):
        if name not in cache:
            cache[name] = read(name)
        arr = cache[name]
        if arr is None:
            return None
        var = ds.variables[name]
        index = [slice(None)] * arr.ndim
        if 'N_PROF' in var.dimensions:
            index[var.dimensions.index('N_PROF')] = p
        if level is not None and 'N_LEVELS' in var.dimensions:
            index[var.dimensions.index('N_LEVELS')] = level
        return arr[tuple(index)]

    def string(name, p, level=None):
        val = value(name, p, level)
        return text_value(val) if val is not None else ''

    for param, _, _ in PARAMETERS:
        for name in (param, param + '_ADJUSTED', param + '_QC', param + '_ADJUSTED_QC'):
            if name in ds.variables and ds.variables[name].dimensions != ('N_PROF', 'N_LEVELS'):
                raise DataError(f'{name} must use the standard (N_PROF, N_LEVELS) dimensions.')
    rows = []
    missing_qc = set()
    rejected = 0
    for p in range(nprof):
        float_id = string('PLATFORM_NUMBER', p) or 'unknown'
        cycle = number(value('CYCLE_NUMBER', p))
        data_mode = string('DATA_MODE', p) or 'R'
        position_qc, time_qc = string('POSITION_QC', p), string('JULD_QC', p)
        lat, lon = number(value('LATITUDE', p)), number(value('LONGITUDE', p))
        if position_qc not in GOOD_QC or lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 360:
            lat, lon = None, None
        elif lon > 180:
            lon -= 360
        timestamp = None
        juld = number(value('JULD', p))
        if juld is not None and time_qc in GOOD_QC:
            var = ds.variables['JULD']
            date = netCDF4.num2date(juld, getattr(var, 'units', 'days since 1950-01-01 00:00:00'),
                                   calendar=getattr(var, 'calendar', 'standard'))
            timestamp = date.strftime('%Y-%m-%dT%H:%M:%SZ')
        modes = {}
        station = value('STATION_PARAMETERS', p)
        parameter_modes = value('PARAMETER_DATA_MODE', p)
        if station is not None and parameter_modes is not None:
            for idx, chars in enumerate(station):
                modes[text_value(chars)] = text_value(parameter_modes[idx])
        base = dict(profile_id=f'{sha[:16]}:{p}', float_id=float_id,
                    cycle_number=int(cycle) if cycle is not None else None,
                    profile_time=timestamp, latitude=lat, longitude=lon,
                    position_qc=position_qc, time_qc=time_qc, data_mode=data_mode,
                    source_file=filename, source_sha256=sha)
        selected = []
        for param, column, prefix in PARAMETERS:
            mode = modes.get(param, data_mode)
            selected_name = param + '_ADJUSTED' if mode in ('A', 'D') else param
            if mode not in ('R', 'A', 'D'):
                selected_name = '__invalid_mode__'
            # BGC raw oxygen is not appropriate for non-expert scientific use.
            if param == 'DOXY' and mode == 'R':
                if param in ds.variables:
                    warnings.append('Raw oxygen is excluded; only adjusted A/D oxygen is exposed.')
                selected_name = '__raw_oxygen_excluded__'
            var = ds.variables.get(selected_name)
            if var is not None:
                units = str(getattr(var, 'units', '')).lower().replace(' ', '')
                allowed = {'PRES': {'decibar', 'decibars', 'dbar'},
                           'TEMP': {'degree_celsius', 'degrees_celsius', 'degreecelsius', 'degc'},
                           'PSAL': {'psu', '1', 'pss-78', 'pss78'},
                           'DOXY': {'micromole/kg', 'micromoles/kg', 'umol/kg', 'micromolekg-1'}}
                if units not in allowed[param]:
                    warnings.append(f'{param} excluded: unsupported or missing units ({units or "missing"}).')
                    selected_name = '__unsupported_units__'
            selected.append((param, column, prefix, mode, selected_name))
        for level in range(nlevels):
            row = dict(base, level_index=level)
            has_measurement = False
            for param, column, prefix, mode, selected_name in selected:
                raw_value = number(value(selected_name, p, level))
                qc = string(selected_name + '_QC', p, level)
                row[prefix + '_mode'] = mode
                row[prefix + '_qc'] = qc or None
                if raw_value is not None:
                    has_measurement = True
                    if not qc:
                        missing_qc.add(param)
                    if qc not in GOOD_QC:
                        rejected += 1
                row[column] = raw_value if qc in GOOD_QC else None
            if has_measurement:
                rows.append(tuple(row.get(col) for col in COLUMNS))
    if not rows:
        raise DataError('No usable profile-level records were found in this file.')
    if missing_qc:
        warnings.append('Missing quality flags: ' + ', '.join(sorted(missing_qc)) + '. Unflagged values are excluded.')
    if rejected:
        warnings.append(f'{rejected:,} measurement values excluded because their quality flag was not 1 or 2.')
    if any(row[list(COLUMNS).index('latitude')] is None for row in rows):
        warnings.append('Some positions are unavailable or excluded by quality control.')
    if any(row[list(COLUMNS).index('profile_time')] is None for row in rows):
        warnings.append('Some timestamps are unavailable or excluded by quality control.')
    return ParsedData(rows, sha, filename, sorted(set(warnings)), nprof)
