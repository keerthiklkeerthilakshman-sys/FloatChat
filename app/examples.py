"""Curated SQL examples: retrieved for Groq, exact matches for key-free demos."""
import re

EXAMPLES = [
    {'question': 'Summarize this dataset', 'sql': '''SELECT COUNT(*) AS observations, COUNT(DISTINCT profile_id) AS profiles,
COUNT(DISTINCT float_id) AS floats, MIN(profile_time) AS first_observation,
MAX(profile_time) AS last_observation, ROUND(AVG(temperature_c),3) AS mean_temperature_c,
COUNT(temperature_c) AS temperature_samples, ROUND(AVG(salinity_psu),3) AS mean_salinity_psu,
COUNT(salinity_psu) AS salinity_samples FROM observations''', 'chart': 'none',
     'assumptions': ['Means are weighted by observations and include all available pressures.']},
    {'question': 'Where are the floats?', 'sql': '''SELECT float_id, profile_id, profile_time, latitude, longitude,
ROUND(AVG(temperature_c),3) AS mean_temperature_c FROM observations
WHERE latitude IS NOT NULL AND longitude IS NOT NULL
GROUP BY profile_id, float_id, profile_time, latitude, longitude ORDER BY profile_time DESC LIMIT 500''',
     'chart': 'map', 'assumptions': ['Each marker is a profile location. At most 500 most recent profiles are shown.']},
    {'question': 'Show temperature by pressure', 'sql': '''SELECT CAST(pressure_dbar / 50 AS INTEGER) * 50 AS pressure_dbar,
ROUND(AVG(temperature_c),3) AS temperature_c, COUNT(temperature_c) AS samples
FROM observations WHERE pressure_dbar >= 0 AND temperature_c IS NOT NULL
GROUP BY 1 ORDER BY 1''', 'chart': 'profile',
     'assumptions': ['Pressure is grouped into 50 dbar bins. Values are observation-weighted means, across all dates and locations.']},
    {'question': 'Show salinity by pressure', 'sql': '''SELECT CAST(pressure_dbar / 50 AS INTEGER) * 50 AS pressure_dbar,
ROUND(AVG(salinity_psu),3) AS salinity_psu, COUNT(salinity_psu) AS samples
FROM observations WHERE pressure_dbar >= 0 AND salinity_psu IS NOT NULL
GROUP BY 1 ORDER BY 1''', 'chart': 'profile',
     'assumptions': ['Pressure is grouped into 50 dbar bins. Values are observation-weighted means, across all dates and locations.']},
    {'question': 'Show monthly average temperature', 'sql': '''SELECT strftime('%Y-%m', profile_time) AS month,
ROUND(AVG(temperature_c),3) AS temperature_c, COUNT(temperature_c) AS samples FROM observations
WHERE profile_time IS NOT NULL AND temperature_c IS NOT NULL GROUP BY 1 ORDER BY 1''', 'chart': 'line',
     'assumptions': ['Monthly means include all available pressures and locations, weighted by observations.']},
    {'question': "What's the temperature near the equator in March?", 'sql': '''SELECT ROUND(AVG(temperature_c),3) AS mean_temperature_c,
COUNT(temperature_c) AS samples FROM observations
WHERE latitude BETWEEN -5 AND 5 AND strftime('%m', profile_time) = '03' ''', 'chart': 'none',
     'assumptions': ['Near the equator means 5°S to 5°N.', 'March includes all available years and pressure levels. The mean is observation-weighted.']},
    {'question': 'Compare temperature and salinity', 'sql': '''SELECT ROUND(AVG(temperature_c),3) AS temperature_c,
ROUND(AVG(salinity_psu),3) AS salinity_psu, float_id, profile_id FROM observations
WHERE temperature_c IS NOT NULL AND salinity_psu IS NOT NULL
GROUP BY float_id, profile_id ORDER BY profile_id LIMIT 500''', 'chart': 'scatter',
     'assumptions': ['Each point is a profile mean across all available pressure levels. At most 500 profiles are shown.']},
    {'question': 'Show the warmest measurements', 'sql': '''SELECT float_id, profile_time, latitude, longitude,
pressure_dbar, temperature_c FROM observations WHERE temperature_c IS NOT NULL
ORDER BY temperature_c DESC LIMIT 10''', 'chart': 'none', 'assumptions': ['The ten highest temperature observations in the selected source.']},
]


def normalized(text):
    return re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()


def exact_example(question):
    return next((dict(e) for e in EXAMPLES if normalized(e['question']) == normalized(question)), None)


def retrieve_examples(question, count=3):
    tokens = set(normalized(question).split()) - {'the', 'a', 'by', 'in', 'show', 'what', 'is'}
    return sorted(EXAMPLES, key=lambda e: len(tokens & set(normalized(e['question']).split())), reverse=True)[:count]
