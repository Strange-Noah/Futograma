"""A malformed row never suppresses the next directory observation."""
import html
import json
import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from . import instant, MADRID
from ..international_discovery import payload


def team(raw,cid):
    data=payload(raw)
    data=(data.get("fallback") or {}).get("team-"+str(cid),data)
    if str(data["details"]["id"])!=str(cid):
        raise ValueError("team")
    return data


def directories(raw,provider,cid,reference,errors):
    if provider=="Torlytics":
        for href in set(re.findall(r'href="(https://torlytics.de/spiel/[^"]+)"',raw)):
            try:
                day=datetime.strptime(href[-10:],"%Y-%m-%d").date().isoformat()
                yield dict(date=day,url=html.unescape(href),catalog_completed=day<=reference)
            except ValueError:
                errors["date"]+=1
        return
    if provider=="Sky":
        for state in re.findall(r'data-state="([^"<>]*&quot;matchURL&quot;[^"<>]*)"',raw):
            try:
                item=json.loads(html.unescape(state))
                path,uid=item["matchURL"].rsplit("/",1)
                if not path.startswith("/football/") or not uid.isdigit() or uid!=str(item["id"]):
                    raise ValueError("directory_id")
                stamp=re.sub(r"(\d)(?:st|nd|rd|th)\b",r"\1",item["start"]["date"])
                d=datetime.strptime(stamp+" 2000","%A %d %B %Y")
                year=int(reference[:4])-int(d.month>int(reference[5:7])+6)
                yield dict(date=d.replace(year=year).date().isoformat(),
                           url="https://www.skysports.com"+path+"/teams/"+uid,
                           catalog_completed=bool(item.get("isResult") and item.get("status")=="FT"))
            except (KeyError,ValueError,AttributeError,TypeError):
                errors["sky_directory_row"]+=1
        return
    fixtures=team(raw,cid)["fixtures"]
    rows=fixtures.get("allFixtures",fixtures.get("allMatches"))
    if isinstance(rows,dict):
        rows=rows["fixtures"]
    for m in rows:
        try:
            status=m["status"]
            href=m.get("pageUrl") or m.get("matchPageUrl")
            if not status.get("finished"):
                continue
            if not href:
                raise ValueError("missing_detail")
            if str(cid) not in {str(m[k]["id"]) for k in ("home","away")}:
                raise ValueError("team_order")
            url=urljoin("https://www.fotmob.com",href)
            u=urlsplit(url)
            if u.netloc!="www.fotmob.com" or u.fragment!=str(m["id"]):
                raise ValueError("detail_id")
            from .scope import match_day,ZONES
            club=cid if cid in ZONES else None
            yield dict(date=match_day(status["utcTime"],club),
                       native=u.fragment,url=url,catalog_completed=True)
        except (KeyError,ValueError,AttributeError,TypeError):
            errors["team_directory_row"]+=1


def players(raw,cid):
    data=team(raw,cid)
    squad=data.get("squad") or []
    if isinstance(squad,dict):
        squad=squad.get("squad") or squad.get("members") or []
    for section in squad:
        if not isinstance(section,dict):
            continue
        title=str(section.get("title","")).casefold()
        if "coach" in title or "staff" in title:
            continue
        for item in section.get("members") or section.get("players") or []:
            if isinstance(item,dict) and str(item.get("id","")).isdigit() and item.get("name"):
                yield str(item["id"]),item["name"]
