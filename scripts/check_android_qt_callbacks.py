"""Validate real APK DEX: p4a's Qt activity forwards directory-picker results.

This complements native-library/manifest checks. A build can contain every Qt
library and still swallow onActivityResult before the Qt superclass sees it.
"""
from pathlib import Path
import argparse
import json
import struct
import zipfile

ACTIVITY='Lorg/kivy/android/PythonActivity;'
QT_BASES={'Lorg/qtproject/qt/android/bindings/QtActivity;',
          'Lorg/qtproject/qt/android/QtActivityBase;'}
CALLBACK_SIGNATURE='(IILandroid/content/Intent;)V'


class CallbackError(ValueError):pass


class Dex:
    def __init__(self,data):
        self.data=data
        if len(data)<112 or not data.startswith(b'dex\n') or data[7]!=0:
            raise CallbackError('Expected a standard DEX header')
        if self.u32(32)!=len(data):raise CallbackError('DEX length does not match header')
        self.strings=[]
        for offset in self.table(56,4):
            position=self.u32(offset);_,position=self.uleb(position)
            stop=data.find(b'\0',position,min(len(data),position+1024*1024))
            if stop<0:raise CallbackError('Unterminated DEX string')
            self.strings.append(data[position:stop].decode('utf-8','replace'))
        self.types=[self.strings[self.u32(offset)] for offset in self.table(64,4)]
        self.protos=[]
        for offset in self.table(72,12):
            return_type=self.u32(offset+4);parameters=self.u32(offset+8);args=[]
            if parameters:
                count=self.u32(parameters)
                if count>65535:raise CallbackError('Invalid DEX parameter list')
                args=[self.types[self.u16(parameters+4+i*2)] for i in range(count)]
            self.protos.append('('+''.join(args)+')'+self.types[return_type])
        self.methods=[dict(owner=self.types[self.u16(offset)],
            signature=self.protos[self.u16(offset+2)],name=self.strings[self.u32(offset+4)])
            for offset in self.table(88,8)]

    def u16(self,offset):return struct.unpack_from('<H',self.data,offset)[0]
    def u32(self,offset):return struct.unpack_from('<I',self.data,offset)[0]
    def table(self,header,width):
        size=self.u32(header);offset=self.u32(header+4)
        if size>1_000_000 or offset+size*width>len(self.data):raise CallbackError('Invalid DEX table bounds')
        return range(offset,offset+size*width,width)
    def uleb(self,offset):
        result=0
        for shift in range(0,35,7):
            if offset>=len(self.data):raise CallbackError('Truncated DEX integer')
            value=self.data[offset];offset+=1;result|=(value&127)<<shift
            if not value&128:return result,offset
        raise CallbackError('Oversized DEX integer')

    def callback(self):
        for offset in self.table(96,32):
            if self.types[self.u32(offset)]!=ACTIVITY:continue
            base=self.types[self.u32(offset+8)];position=self.u32(offset+24)
            if not position:raise CallbackError('PythonActivity has no DEX class data')
            counts=[]
            for _ in range(4):value,position=self.uleb(position);counts.append(value)
            if sum(counts)>1_000_000:raise CallbackError('Oversized DEX class data')
            for _ in range(counts[0]+counts[1]):
                _,position=self.uleb(position);_,position=self.uleb(position)
            found=[]
            for count in counts[2:]:
                method_id=0
                for _ in range(count):
                    diff,position=self.uleb(position);method_id+=diff
                    _,position=self.uleb(position);code,position=self.uleb(position)
                    method=self.methods[method_id]
                    if method['name']=='onActivityResult' and method['signature']==CALLBACK_SIGNATURE:
                        found.append(self.analyze_code(code))
            if len(found)!=1:raise CallbackError('Expected one compiled PythonActivity.onActivityResult')
            return dict(base=base,**found[0])
        return None

    def analyze_code(self,offset):
        if not offset:raise CallbackError('Activity-result callback has no executable code')
        count=self.u32(offset+12)
        if count>1_000_000 or offset+16+2*count>len(self.data):raise CallbackError('Invalid DEX code bounds')
        words=struct.unpack_from('<'+'H'*count,self.data,offset+16)
        position=0;super_calls=[];first_branch=None;first_return=None
        while position<count:
            opcode=words[position]&255
            if opcode in (0x6f,0x75):
                method=self.methods[words[position+1]]
                if method['name']=='onActivityResult' and method['signature']==CALLBACK_SIGNATURE:
                    super_calls.append(dict(position=position,**method))
            if (0x28<=opcode<=0x2c or 0x32<=opcode<=0x3d) and first_branch is None:first_branch=position
            if opcode in range(0x0e,0x12) and first_return is None:first_return=position
            position+=instruction_width(words,position)
            if position>count:raise CallbackError('Truncated DEX instruction')
        calls=[call for call in super_calls if call['owner'] in QT_BASES]
        forwarded=(len(calls)==1 and (first_branch is None or calls[0]['position']<first_branch)
                   and (first_return is None or calls[0]['position']<first_return))
        return dict(forwarded_before_early_return=forwarded,super_calls=super_calls,
                    first_branch=first_branch,first_return=first_return)


def instruction_width(words,position):
    opcode=words[position]&255
    if opcode==0:
        payload=words[position]>>8
        if not payload:return 1
        if position+1>=len(words):raise CallbackError('Truncated DEX payload')
        if payload==1:return 4+2*words[position+1]
        if payload==2:return 2+4*words[position+1]
        if payload==3:
            size=words[position+2]|words[position+3]<<16
            return 4+(words[position+1]*size+1)//2
        raise CallbackError('Unknown DEX payload')
    if opcode in (3,6,9,0x14,0x17,0x1b,0x24,0x25,0x26,0x2a,0x2b,0x2c,0xfc,0xfd) or 0x6e<=opcode<=0x72 or 0x74<=opcode<=0x78:return 3
    if opcode==0x18:return 5
    if opcode in (0xfa,0xfb):return 4
    if (opcode in (2,5,8,0x13,0x15,0x16,0x19,0x1a,0x1c,0x1f,0x20,0x22,0x23,0x29,0xfe,0xff)
            or 0x2d<=opcode<=0x3d or 0x44<=opcode<=0x6d or 0x90<=opcode<=0xaf or 0xd0<=opcode<=0xe2):return 2
    if (1<=opcode<=0x12 or opcode in (0x1d,0x1e,0x21,0x27,0x28)
            or 0x7b<=opcode<=0x8f or 0xb0<=opcode<=0xcf):return 1
    raise CallbackError(f'Unsupported DEX opcode 0x{opcode:02x} in activity callback')


def inspect_apk(path):
    records=[];total=0
    try:
        with zipfile.ZipFile(path) as archive:
            members=[entry for entry in archive.infolist() if entry.filename.startswith('classes') and entry.filename.endswith('.dex') and '/' not in entry.filename]
            if not 1<=len(members)<=32:raise CallbackError('APK has no supported DEX entries')
            for entry in members:
                total+=entry.file_size
                if total>128*1024*1024:raise CallbackError('APK DEX data exceeds validation limit')
                record=Dex(archive.read(entry)).callback()
                if record:records.append(dict(dex=entry.filename,**record))
    except (IndexError,struct.error,KeyError,UnicodeError) as error:
        raise CallbackError('Malformed APK DEX: '+str(error)) from error
    passed=(len(records)==1 and records[0]['base'] in QT_BASES and records[0]['forwarded_before_early_return'])
    return dict(ok=passed,activity=ACTIVITY,callbacks=records)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apk',type=Path,required=True)
    parser.add_argument('--output',type=Path);args=parser.parse_args()
    try:
        result=inspect_apk(args.apk)
        if args.output:args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
        if not result['ok']:raise CallbackError('Compiled Qt PythonActivity does not forward onActivityResult to Qt before early returns')
        print('OK compiled Qt activity forwards system directory results before legacy listener checks')
    except (OSError,ValueError,zipfile.BadZipFile) as error:parser.exit(1,str(error)+'\n')


if __name__=='__main__':main()
