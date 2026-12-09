"""Round 4: Oracle keyword syntax for Citco."""
import json
from targets import HTTP, TIMEOUT
H = "https://fa-euxc-saasfaprod1.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
V = {
 "a": "?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=CX_1,keyword=intern,limit=50,sortBy=POSTING_DATES_DESC",
 "b": '?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=CX_1,keyword=%22intern%22,limit=50',
 "c": "?onlyData=true&finder=findReqs;siteNumber=CX_1,facetsList=LOCATIONS%3BWORK_LOCATIONS%3BTITLES%3BCATEGORIES,limit=50,keyword=%22intern%22,sortBy=RELEVANCY",
 "d": "?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber=CX_1,limit=50,offset=0,keyword=software%20engineering%20intern",
}
out = {}
for k, q in V.items():
    try:
        r = HTTP.get(H + q, timeout=TIMEOUT)
        d = r.json()
        it = (d.get("items") or [{}])[0]
        out[k] = {"status": r.status_code, "total": it.get("TotalJobsCount"), "keyword": it.get("Keyword"),
                  "titles": [(x.get("Title"), x.get("PrimaryLocation")) for x in it.get("requisitionList", [])][:15]}
    except Exception as e:
        out[k] = {"error": str(e)[:300]}
json.dump(out, open("probe_src_result.json", "w"), indent=1)
