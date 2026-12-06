"""Screenshots of real read-only pages plus a labeled isolated chart regression."""
import json,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
OUT=ROOT/'artifacts/project-continuation-2026-11-09'


def main():
    pages=['booking-history','booking-cancelled','forecast','staff-pos','chart-model-qa']
    results={}
    for page in pages:
        subprocess.run([sys.executable,'scripts/stripe_batch_browser_check.py','--url',(OUT/(page+'.html')).as_uri(),'--out',str(OUT/page),'--full-page'],cwd=ROOT,check=True)
        rows=json.loads((OUT/page/'results.json').read_text(encoding='utf-8'))
        errors=json.loads((OUT/page/'javascript-errors.json').read_text(encoding='utf-8'))
        results[page]={'measurements':rows,'javascript_errors':errors}
        if errors:raise AssertionError(page+': browser JavaScript error')
        if any(row['scrollWidth']>row['width'] for row in rows):raise AssertionError(page+': document horizontal overflow')
        if page=='forecast' and any(row.get('forecastPeriod')!='14' or not row.get('forecastModel') or not row.get('forecastNotice') for row in rows):raise AssertionError('Forecast model/period not rendered')
        if page=='booking-cancelled' and any(row.get('checkboxWidth')!=18 for row in rows):raise AssertionError('Rebook checkbox size incorrect')
        if page=='chart-model-qa' and any(not row.get('qaChartModelPassed') for row in rows):raise AssertionError('Chart displayed first model instead of selected model')
    (OUT/'browser-summary.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
    print('PASS: real-data pages responsive; selected-model chart regression passes; zero JavaScript errors')


if __name__=='__main__':main()
