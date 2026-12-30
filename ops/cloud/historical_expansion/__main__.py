"""Run on a dedicated historical directory. No production or scheduling actions."""
import argparse
from ops.cloud.historical_local_state import exclusive
from . import intake, club, verification, players, national, audit, rosters, linked, delivery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True)
    parser.add_argument('--limit',type=int,default=100)
    parser.add_argument('--cursor-calls',type=int,default=0)
    parser.add_argument('steps',nargs='+',choices=['deliver','catalogues','independent','panels','stage',
                                                   'profiles','national','audit','register','linked'])
    args = parser.parse_args()
    intake.require(0<args.limit<=2000 and 0<=args.cursor_calls<=5000,'REQUEST_BUDGET')
    job = intake.Intake(args.root)
    run = dict(deliver=lambda:delivery.deliver(job),catalogues=job.directories,independent=lambda:verification.collect(job),
               panels=lambda:job.acquire(args.limit),stage=lambda:club.stage(job),
               profiles=lambda:players.fetch(job,args.limit,args.cursor_calls),
               register=lambda:rosters.collect(job,args.limit),linked=lambda:linked.collect(job,args.limit),
               national=lambda:national.collect(job,args.limit),audit=lambda:audit.check(job))
    with exclusive(job.work):
        for step in args.steps:
            run[step]()


if __name__=='__main__':
    main()
