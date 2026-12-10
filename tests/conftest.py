import os

# Tests see only the public layers: no config/local/, no branding/brand.local/.
os.environ["PLANET_GEOCODER_PUBLIC_ONLY"] = "1"
