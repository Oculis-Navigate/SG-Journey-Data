import unittest
import station_timing as s


def station(areas, platforms):
    return {'id':'s','areas':[{'level':floor,'kinds':[kind],'area_verbatim':text} for floor,kind,text in areas],
            'platforms':[{'label':label,'level':floor,'line_keys':lines} for label,floor,lines in platforms]}


def p(stop,lat=1.3,lon=103.8):return {'kind':'platform','station':'s','stopID':stop,'coordinate':[lat,lon]}
def e(lat=1.3,lon=103.8):return {'kind':'entrance','station':'s','coordinate':[lat,lon]}


class StationTimingTests(unittest.TestCase):
    def test_line_specific_levels_and_long_horizontal_link(self):
        st=station([('B1','concourse','NEL Concourse'),('B2','concourse','DTL Concourse'),('B2','transfer_connection','Transfer Linkway between North East Line and Downtown Line Concourses'),('L1','street_level','Street Level')], [('A','B2',['NEL']),('A','B3',['DTL'])])
        opts={'a':s.boarding_options(st,{'platform_code':'A'},{'NEL'}),'b':s.boarding_options(st,{'platform_code':'A'},{'DTL'})}
        self.assertEqual(opts,{'a':[('NEL','B2','B1')],'b':[('DTL','B3','B2')]})
        ab=s.estimate(p('a'),p('b',lat=1.30182),{'s':st},opts)
        self.assertGreaterEqual(ab[0],202);self.assertEqual(ab[4]['floorTransitions'],3);self.assertGreater(ab[1],280);self.assertEqual(ab[4]['kind'],'transfer')
        self.assertIsNone(ab[2]);self.assertIsNone(ab[3])
        access=s.estimate(e(),p('a'),{'s':st},opts);self.assertEqual(access[4]['floorTransitions'],2);self.assertEqual(access[4]['kind'],'access')
        self.assertEqual(s.estimate(p('a'),e(),{'s':st},opts)[4]['kind'],'egress')

    def test_coincident_platforms_are_positive_and_unpaid_explicit(self):
        st=station([('L2','concourse','NSEWL Concourse')],[('A','L3',['NSEWL']),('B','L3',['NSEWL'])])
        opts={'a':s.boarding_options(st,{'platform_code':'A'},{'NSL'}),'b':s.boarding_options(st,{'platform_code':'B'},{'EWL'})}
        row=s.estimate(p('a'),p('b'),{'s':st},opts)
        self.assertEqual(row[:2],[36,60]);self.assertGreaterEqual(row[4]['spreadSeconds'],60)
        st=station([('B1','concourse','NSL Concourse'),('B2','concourse','DTL Concourse'),('B1','unpaid_link','Unpaid Link between North–South Line and Downtown Line Concourses')],[('A','B2',['NSL']),('A','B4',['DTL'])])
        opts={'a':s.boarding_options(st,{'platform_code':'A'},{'NSL'}),'b':s.boarding_options(st,{'platform_code':'A'},{'DTL'})}
        row=s.estimate(p('a'),p('b',lat=1.3012),{'s':st},opts)
        self.assertEqual(row[4]['floorTransitions'],4);self.assertEqual(row[4]['kind'],'unpaidTransfer')
        self.assertGreater(row[1],250)

    def test_tanah_merah_branch_requires_the_concourse_only_for_the_other_island(self):
        st=station([('L1','concourse','EWL Concourse')],[(x,'L2',['EWL']) for x in 'ADEF'])
        stops={'east':{'platform_code':'A'},'arriving':{'platform_code':'D / E'},
               'departing':{'platform_code':'D/E'},'west':{'platform_code':'F'}}
        st.update(id='tanah-merah',codes=['EW4'],gtfs_matches=[{'stop_id':'EW4','child_stop_ids':list(stops)}])
        for item in st['platforms']:
            if item['label'] in 'DE':item['source_group_label']='D/E'
        pairs=s.separate_island_pairs(st,stops)
        self.assertEqual(pairs,{('east','arriving'),('arriving','east'),('east','departing'),('departing','east')})
        self.assertFalse(s.separate_island_pairs({**st,'id':'other'},stops))
        opts={key:s.boarding_options(st,stop,{'EWL'}) for key,stop in stops.items()}
        st['separate_island_pairs']=pairs
        for a,b in [(a,b) for a in stops for b in stops if a != b]:
            x,y=({**p(k),'station':st['id']} for k in [a,b])
            row=s.estimate(x,y,{st['id']:st},opts)
            self.assertEqual(row[4]['floorTransitions'],2 if (a,b) in pairs else 0)
            self.assertEqual(row[:2],[36,150 if (a,b) in pairs else 60])
            self.assertEqual(row[4]['spreadSeconds'],50 if (a,b) in pairs else 60)
            self.assertEqual(row[4]['kind'],'transfer')
        # The minimum must not truncate a longer structural estimate or
        # change a different two-floor transfer.
        self.assertEqual(s.duration_seconds(180,2,'transfer',True),240)
        self.assertEqual(s.duration_seconds(36,2,'transfer',False),120)
        st['platforms'][1]['source_group_label']=None
        self.assertFalse(s.separate_island_pairs(st,stops))

    def test_direction_specific_platform_link_avoids_concourse_detour(self):
        st=station([('B1','concourse','TEL Concourse'),('B2','concourse','DTL Upper Concourse'),('B4','concourse','DTL Lower Concourse'),('B2','transfer_connection','Transfer Link between Downtown Line Platform B and Thomson–East Coast Line Platforms'),('B4','transfer_connection','Transfer Link between Downtown Line Platform A and Thomson–East Coast Line Platforms'),('B3','unpaid_link','Unpaid Link between Downtown Line Concourse')],[('A','B4',['DTL']),('B','B2',['DTL']),('C','B3',['TEL'])])
        opts={k:s.boarding_options(st,{'platform_code':label},{line}) for k,label,line in [('a','A','DTL'),('b','B','DTL'),('c','C','TEL')]}
        for key in ('a','b'):
            row=s.estimate(p(key),p('c',lat=1.3008),{'s':st},opts)
            self.assertEqual(row[4]['floorTransitions'],1)
            self.assertEqual(row[4]['kind'],'transfer') # unrelated unpaid link is not this pair
        self.assertEqual(s.transitions('L3','B2'),4)

    def test_grouped_platforms_unique_label_and_unknown(self):
        st=station([('B1','concourse','CCL/DTL Concourse')],[('A','B2',[]),('C','B3',[])])
        opts={'x':s.boarding_options(st,{'platform_code':'A / C'},{'DTL'}),'y':s.boarding_options(st,{'platform_code':'A'},{'CCL'})}
        self.assertEqual(len(opts['x']),2)
        row=s.estimate(e(),p('x'),{'s':st},opts)
        self.assertEqual(row[4]['floorTransitions'],3) # slower plausible variant, inc assumed exit level
        self.assertEqual(s.boarding_options(st,{'platform_code':'A / X'},{'DTL'}),[])
        self.assertIsNone(s.estimate(e(),p('unknown'),{'s':st},opts))
        self.assertIsNone(s.level('P'));self.assertEqual(s.transitions('P','P'),0)


if __name__=='__main__':unittest.main()
