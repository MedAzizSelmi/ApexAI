from apex_core.ingestion.slugs import slugify, unique_slug


def test_slugify_handles_accents_and_punctuation():
    assert slugify("Nico Hülkenberg") == "nico-hulkenberg"
    assert slugify("Sergio Pérez") == "sergio-perez"
    assert slugify("Autódromo José Carlos Pace") == "autodromo-jose-carlos-pace"
    assert slugify("  Red Bull  ") == "red-bull"
    assert slugify("!!!") == "unnamed"


def test_unique_slug_appends_a_counter():
    taken = {"nelson-piquet"}
    assert unique_slug("nelson-piquet", taken) == "nelson-piquet-2"
    assert unique_slug("nelson-piquet", taken) == "nelson-piquet-3"
    assert unique_slug("ayrton-senna", taken) == "ayrton-senna"
    assert {"nelson-piquet-2", "nelson-piquet-3", "ayrton-senna"} <= taken
