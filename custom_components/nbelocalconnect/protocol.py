#! /usr/bin/python
# -*- coding: utf-8 -*-
from __future__ import print_function
import socket
import select
from random import randrange
import time
from Crypto.PublicKey import RSA
import base64
from .frames import Request_frame, Response_frame
from os import urandom
from random import SystemRandom, randrange
#import xtea
import logging

_LOGGER = logging.getLogger(__name__)

class Proxy:
    root = ('settings', 'operating_data', 'advanced_data', 'consumption_data', 'event_log','sw_versions','info')
    settings = ('boiler', 'hot_water', 'regulation', 'weather', 'weather2', 'oxygen', 'cleaning', 'hopper', 'fan', 'auger', 'ignition', 'pump', 
        'sun', 'vacuum', 'misc', 'alarm', 'manual')
    consumption_data = ('total_hours', 'total_days', 'total_months', 'total_years', 'dhw_hours', 'dhw_days', 'dhw_months', 'dhw_years', 'counter')

    def __init__(self, password, port=8483, addr=None, serialnumber=None):
        self.password = password
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for p in range(port+1, 9999):
            try:
                s.bind(('', p))
                break
            except socket.error:
                if p==9999:
                    print ('No free port found')
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.settimeout(7)
        self.s = s
        request = Request_frame()
        self.response = Response_frame(request)

        request.function = 0
        request.payload = 'NBE Discovery'
        if serialnumber:
            request.controllerid = serialnumber
        request.sequencenumber = randrange(0,100)

        data = None
        server = None
        last_error = None

        # Prefer direct IP when provided. This works across routed VLANs.
        # If direct IP fails and a serial number is provided, fall back to broadcast discovery.
        if addr and addr != '<broadcast>':
            try:
                self.s.sendto(request.encode(), (addr, port))
                data, server = self.s.recvfrom(4096)
            except (socket.timeout, socket.error, OSError) as e:
                last_error = e

        if data is None:
            if not serialnumber and addr != '<broadcast>':
                raise last_error if last_error else TimeoutError('No response from boiler')
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                self.s.sendto(request.encode(), ('<broadcast>', port))
                data, server = self.s.recvfrom(4096)
            finally:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 0)

        self.addr = server

        self.response.decode(data)
        res = self.response.parse_payload()
        if 'Serial' in res:
            self.serial = res['Serial']
        if 'IP' in res:
            self.ip = res['IP']

        request.payload = 'misc.rsa_key'
        request.function = 1
        request.sequencenumber = (request.sequencenumber % 99) + 1
        request.public_key = None
        try:
            self.s.sendto(request.encode(), self.addr)
            data, server = self.s.recvfrom(4096)
            self.response.decode(data)
            key = self.response.payload.split('rsa_key=')[1]
            key = base64.b64decode(key)
            request.public_key = RSA.importKey(key)
        except Exception as e:
            _LOGGER.warning(
                "RSA key not available, continuing without it "
                "(changing settings will not work): %s", e
            )

        serial_from_boiler = str(res.get('Serial', '')).strip()
        if serial_from_boiler.isdigit():
            request.controllerid = serial_from_boiler.zfill(6)

        request.pincode = self.password
        self.request = request

    def get(self, d=None):
        d = d.rstrip('/').split('/')
        if d[0] == None or d[0] == '*':
            return [p + '/' for p in self.root]
        elif d[0] == 'settings':
            if len(d) == 1:
                return ['settings/%s/'%s for s in self.settings]
            elif d[1] in self.settings:
                if len(d) == 2:
                    response = self.make_request(1, d[1] + '.*')
                    return ['settings/%s/%s'%(d[1], s) for s in response.payload.split(';')]
                else:
                    response = self.make_request(1, d[1] + '.' + d[2])
                    try:
                        return (response.payload.split('=', 1)[1],)
                    except IndexError:
                        return (response.payload,)
            else:
                return []
        elif d[0] in ('operating_data', 'advanced_data'):
            if d[0] == 'operating_data':
                f = 4
            else:
                f = 5
            if len(d) == 1:
                response = self.make_request(f, '*')
                return [d[0] + '/' + s for s in response.payload.split(';')]
            elif len(d) == 2:
                response = self.make_request(f, d[1])
                try:
                    return (response.payload.split('=')[1],)
                except IndexError:
                    return (response.payload,)
        elif d[0] == 'consumption_data':
            if len(d) == 1:
                return [d[0] + '/' + s for s in self.consumption_data]
            elif d[1] in self.consumption_data:
                response = self.make_request(6, d[1])
                return [d[0] + '/' + s for s in response.payload.split(';')]
            else:
                return []
        elif d[0] == 'sw_versions':
            if len(d) == 1:
                response = self.make_request(10, '')
                return [s for s in response.payload.split(';')]
            else:
                return []
        elif d[0] == 'info':
            if len(d) == 1:
                response = self.make_request(9, '')
                return [s for s in response.payload.split(';')]
            else:
                return []
        elif d[0] == 'event_log':
            if len(d) == 1:
                now = time.strftime('%y%m%d:%H%M%S;',time.localtime())
                response = self.make_request(8, now)
                return response.payload.split(';')
            else:
                response = self.make_request(8, d[1])
                return response.payload.split(';')

    def set(self, path=None, value=None):
        d = path.rstrip('/').split('/')
        if d[0] == None or d[0] == '*':
            return ('settings',)
        elif len(d) == 3 and d[1] in self.settings and value is not None :
            previous_timeout = self.s.gettimeout()
            try:
                self.s.settimeout(5)
                response = self.make_request(
                    2, '.'.join(d[1:3]) + '=' + value, encrypt=True
                )
            finally:
                self.s.settimeout(previous_timeout)
            if response.status == 0:
                return ('OK',)
            else:
                return (response.payload,)
        else:
            return self.get(path)

    @classmethod
    def discover(cls, password, port, serialnumber):
        return cls(password, port, addr='<broadcast>', serialnumber=serialnumber)

    def make_request(self, function, payload, encrypt=False, key=None):
        #print(' '.join([hex(ord(ch)) for ch in c.framedata]))
        self.request.sequencenumber = (self.request.sequencenumber % 99) + 1
        self.request.payload = payload
        self.request.function = function
        self.request.encrypted = encrypt
        self.request.pincode = self.password
        _LOGGER.debug(f"Making request to boiler. encrypt={encrypt}, Seqno={self.request.sequencenumber}, pw={self.request.pincode}")
        # Discard queued packets without waiting for new packets.
        previous_timeout = self.s.gettimeout()
        try:
            self.s.setblocking(False)
            for _ in range(64):
                try:
                    self.s.recvfrom(4096)
                except BlockingIOError:
                    break
        finally:
            self.s.settimeout(previous_timeout)

        self.s.sendto(self.request.encode(), self.addr)
        data, server = self.s.recvfrom(4096)
        self.response.decode(data)
        return self.response

    def __enter__(self):
        return self

    def __exit__(self, password, port=8483, addr=None, serialnumber=None):
        self.s.close()

class Controller:
    def __init__(self, host, password, port=1900, seqnums=True):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind((host, port))
        self.password = password
        self.request = V3_request_frame()
        self.response = V3_response_frame(self.request)

        if seqnums:
            self.seqnums = 0
        else:
            self.seqnums = None

    def run(self):
        while True:
            d = self.s.recvfrom(1024)
            data = d[0]
            addr = d[1]
            self.request.decode(data)
            print ('< ' + self.request.payload.decode('ascii'))
            # discovery response
            if self.request.function == 0:
                self.response.function = self.request.function
                self.response.payload = 'Serial=1234;IP=%s'%addr[0]
                self.response.status = 0
                frame = self.response.encode()
                self.s.sendto(frame , addr)
                print ('  > ' + frame.decode('ascii'))
            else:
                # check password
                if True: #self.requset.pincode == self.password:
                    if self.request.function == 1:
                        self.response.function = self.request.function
                        if self.request.payload == 'boiler.temp':
                            self.response.payload = 'boiler.temp=90'
                            self.response.status = 0
                        elif self.request.payload == 'misc.rsa_key':
                            self.response.payload = 'casyugdyasguyagusduaysgdaysudyasgdyuasdgua'
                            self.response.status = 0
                        frame = self.response.encode()
                        self.s.sendto(frame , addr)
                    else:
                        self.response.function = self.request.function
                        self.response.payload = 'illegal function'
                        self.response.status = 1
                        frame = self.response.encode()
                        self.s.sendto(frame , addr)
                    print ('  > ' + frame.decode('ascii'))
                else:
                    self.response.function = self.request.function
                    self.response.payload = 'wrong password'
                    self.response.status = 1
                    frame = self.response.encode()
                    self.s.sendto(frame , addr)
                    print ('  > ' + frame.decode('ascii'))

