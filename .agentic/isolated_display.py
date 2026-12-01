"""Pixel-only observation of an isolated Linux browser.

The worker never receives host DISPLAY, Wayland or Xauthority configuration.
A private Xvfb is captured to raw RGB frames through a one-way inherited pipe.
The host viewer accepts no worker input other than fixed-format pixel bytes.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from platform_compat import stop_owned

WIDTH=1280
HEIGHT=800
FPS=5
SIZE=f'{WIDTH}x{HEIGHT}'


class DisplayUnavailable(RuntimeError):
    pass


def binary(name):
    path=shutil.which(name,path=os.defpath+':/usr/local/bin:/usr/sbin')
    if not path:
        raise DisplayUnavailable(f'Visible isolated Chromium requires installed {name}')
    return path


@contextmanager
def host_viewer():
    if sys.platform!='linux':
        raise DisplayUnavailable('Pixel-only isolated display currently requires Linux')
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        raise DisplayUnavailable('Visible Chromium requires a graphical desktop')
    player=binary('ffplay')
    binary('Xvfb');binary('ffmpeg')
    read_fd,write_fd=os.pipe()
    viewer=None
    try:
        allowed={'PATH','HOME','USER','LOGNAME','LANG','LC_ALL','LC_CTYPE','DISPLAY',
                 'WAYLAND_DISPLAY','XDG_RUNTIME_DIR','XAUTHORITY','SDL_VIDEODRIVER'}
        env={k:v for k,v in os.environ.items() if k in allowed}
        env['PATH']=os.defpath+':/usr/local/bin'
        viewer=subprocess.Popen([player,'-loglevel','error','-f','rawvideo','-pixel_format','rgb24',
            '-video_size',SIZE,'-framerate',str(FPS),'-window_title','Gaston isolated browser',
            '-autoexit','-an','-i','pipe:0'],stdin=read_fd,stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,env=env,start_new_session=True)
        os.close(read_fd);read_fd=None
        identity=os.fstat(write_fd)
        yield {'fd':write_fd,'device':identity.st_dev,'inode':identity.st_ino},viewer
    finally:
        if read_fd is not None:os.close(read_fd)
        os.close(write_fd)
        if viewer is not None:
            try:viewer.wait(timeout=5)
            except subprocess.TimeoutExpired:stop_owned(viewer,isolated_group=True)


def _frames(log):
    data=os.pread(log.fileno(),1024*1024,0)
    matches=re.findall(rb'^frame=([0-9]+)\s*$',data,re.M)
    return max(map(int,matches),default=0)


@contextmanager
def capture(spec):
    """Start only private display processes, close inherited output before tests."""
    if (not isinstance(spec,dict) or set(spec)!={'fd','device','inode'} or
            any(type(spec[k]) is not int for k in spec) or spec['fd']<3):
        raise DisplayUnavailable('Invalid isolated display output descriptor')
    fd=spec['fd']
    actual=os.fstat(fd)
    if (not stat.S_ISFIFO(actual.st_mode) or
            (actual.st_dev,actual.st_ino)!=(spec['device'],spec['inode'])):
        raise DisplayUnavailable('Isolated display output is not the owned pixel pipe')
    display_read=display_write=None
    server=recorder=None
    evidence={'mode':'private_xvfb_raw_pixels','frames':0,'cleanup':'pending'}
    with tempfile.TemporaryFile() as progress:
        try:
            xvfb=binary('Xvfb');ffmpeg=binary('ffmpeg')
            display_read,display_write=os.pipe()
            env={'PATH':os.defpath+':/usr/local/bin','HOME':os.environ.get('HOME','/tmp'),
                 'TMPDIR':'/tmp','LC_ALL':'C'}
            server=subprocess.Popen([xvfb,'-displayfd',str(display_write),'-screen','0',SIZE+'x24',
                '-nolisten','tcp','-ac','-noreset'],pass_fds=(display_write,),
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                env=env,start_new_session=True)
            os.close(display_write);display_write=None
            ready,_,_=select.select([display_read],[],[],10)
            raw=os.read(display_read,32).strip() if ready else b''
            os.close(display_read);display_read=None
            if not re.fullmatch(rb'[0-9]{1,5}',raw) or server.poll() is not None:
                raise DisplayUnavailable('Private Xvfb did not become ready')
            display=':'+raw.decode('ascii')
            recorder=subprocess.Popen([ffmpeg,'-nostdin','-hide_banner','-loglevel','error',
                '-progress','pipe:2','-stats_period','0.25','-f','x11grab',
                '-framerate',str(FPS),'-video_size',SIZE,'-i',display,
                '-f','rawvideo','-pix_fmt','rgb24','pipe:1'],stdin=subprocess.DEVNULL,
                stdout=fd,stderr=progress,env={**env,'DISPLAY':display},start_new_session=True)
            os.close(fd);fd=None
            deadline=time.monotonic()+15
            while time.monotonic()<deadline and recorder.poll() is None:
                if _frames(progress)>0:break
                time.sleep(.1)
            else:raise DisplayUnavailable('Private display did not deliver raw frames to the viewer')
            yield display,evidence
            if recorder.poll() is not None:
                raise DisplayUnavailable('Private display capture ended before verification completed')
            evidence['frames']=_frames(progress)
        finally:
            if fd is not None:os.close(fd)
            if display_read is not None:os.close(display_read)
            if display_write is not None:os.close(display_write)
            for proc in (recorder,server):
                if proc is not None:stop_owned(proc,isolated_group=True)
            evidence['cleanup']='complete'
