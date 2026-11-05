"""Private structured failures without request bodies, evidence, or credentials."""
import datetime as dt
import json
import os
from pathlib import Path
import traceback


def record(root, method, endpoint, error):
    try:
        directory = root/'.local/dashboard';directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        frames = [{'file':Path(frame.filename).name,'line':frame.lineno,'function':frame.name}
            for frame in traceback.extract_tb(error.__traceback__)[-8:]]
        event = {'at':dt.datetime.now(dt.timezone.utc).isoformat(),'code':'DASHBOARD_API_ERROR',
            'method':method,'endpoint':endpoint[:200],'exception':type(error).__name__,'frames':frames}
        descriptor = os.open(directory/'errors.jsonl',os.O_WRONLY|os.O_APPEND|os.O_CREAT,0o600)
        with os.fdopen(descriptor,'w') as stream:stream.write(json.dumps(event)+'\n')
    except OSError:
        pass
