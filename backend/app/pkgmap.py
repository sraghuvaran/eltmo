"""Python import names that differ from the pip package that provides them."""
from __future__ import annotations

PIP_NAMES = {
    "yaml": "pyyaml", "PIL": "pillow", "bs4": "beautifulsoup4", "dateutil": "python-dateutil", "sklearn": "scikit-learn",
    "cv2": "opencv-python", "jwt": "pyjwt", "dotenv": "python-dotenv", "googleapiclient": "google-api-python-client",
    "serial": "pyserial", "Crypto": "pycryptodome", "MySQLdb": "mysqlclient", "psycopg2": "psycopg2-binary", "psycopg": "psycopg[binary]>=3.1",
    "sqlalchemy": "sqlalchemy>=2.0", "pymysql": "pymysql", "pymssql": "pymssql", "oracledb": "oracledb",
    "pyarrow": "pyarrow", "fsspec": "fsspec", "s3fs": "s3fs", "gcsfs": "gcsfs", "adlfs": "adlfs",
}


def pip_name(module: str) -> str:
    """The pip requirement for a top-level import name."""
    root = module.split(".")[0]
    return PIP_NAMES.get(root, root)
