"""Pure helpers of the long-meeting comparison and the local run; their libraries are not needed here."""
import importlib.util,unittest
from pathlib import Path


def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).resolve().parents[1]/'scripts'/(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


meeting=load('compare_meeting')
local=load('run_local_models')


def caption(number,start,end,speaker):
    return {'caption':number,'start':start,'end':end,'speaker':speaker}


class MeetingTests(unittest.TestCase):
    def test_window_is_the_longest_stretch_within_the_speaker_limit(self):
        words=[caption(0,0,10,'a'),caption(1,10,20,'b'),caption(2,20,35,'c'),caption(3,35,40,'b')]
        self.assertEqual(meeting.longest_window(words,limit=2,minimum=15),{'start':10,'end':40,'speakers':2})

    def test_the_earliest_of_equal_windows_wins_and_a_short_one_is_refused(self):
        words=[caption(0,0,10,'a'),caption(1,10,20,'b'),caption(2,20,30,'c')]
        self.assertEqual(meeting.longest_window(words,limit=2,minimum=20)['start'],0)
        self.assertIsNone(meeting.longest_window(words,limit=2,minimum=21))

    def test_segment_times_are_counted_from_the_first_clock_time(self):
        movie={'movieList':[{'realTime':'10:06:00','subList':[
            {'realTime':'10:06:00','playTime':'00:01:00','movieTitle':'Kim 위원장'},
            {'realTime':'10:07:30','playTime':'00:00:30','movieTitle':'Lee 질의 / Park 답변'}]}]}
        self.assertEqual([(s,e,sorted(n)) for s,e,n,_ in meeting.segment_list(movie,{'Kim','Lee','Park'})],
                         [(0,60,['Kim']),(90,120,['Lee','Park'])])


class UnitTests(unittest.TestCase):
    def test_pieces_of_a_word_are_one_word_for_the_word_scores(self):
        units=meeting.mark_glued([{'text':'ab','speaker':'1'},{'text':'cd','speaker':'1'},{'text':' ef','speaker':'1'},
                                  {'text':'gh','speaker':'2'}])
        self.assertEqual(meeting.spoken(units),[('1','abcd'),('1',' efgh')])
        self.assertEqual(meeting.spoken(units,True),[('1','abcd'),('1',' ef'),('2','gh')])

    def test_words_of_an_untranscribed_interval_are_those_whose_middle_is_inside(self):
        words=[{'start':0,'end':2},{'start':2,'end':4},{'start':4,'end':6}]
        self.assertEqual(meeting.within(words,[(2,4)]),{1})


class LocalRunTests(unittest.TestCase):
    def test_the_larger_of_the_two_peak_figures_is_kept(self):
        report='  2000000000  maximum resident set size\n  3500000000  peak memory footprint\n'
        self.assertEqual(local.parse_peak_gb(report),3.5)
        self.assertIsNone(local.parse_peak_gb('no figures'))

    def test_each_limit_stops_the_run(self):
        limits={'swap_gb':4,'disk_gb':8,'minutes':15}
        self.assertIsNone(local.breach(4,8,900,limits))
        self.assertIn('swap',local.breach(4.1,20,1,limits))
        self.assertIn('disk',local.breach(0,7.9,1,limits))
        self.assertIn('minutes',local.breach(0,20,901,limits))


if __name__=='__main__':unittest.main()
