import pandas as pd
from ortools.sat.python import cp_model
import csv
import os
import re
import datetime as dt
from typing import List, Dict, Set, Tuple
import argparse
from pathlib import Path

# Constants
TEAMS = ['Astra', 'Juvo', 'Infinitum', 'Terra']

def parse_team_preferences(team_str: str) -> Set[str]:
    """Extract team preferences from the teams string."""
    teams = set()
    if pd.isna(team_str) or not team_str:
        return teams
    
    # Map full team names to short codes
    for team in TEAMS:
        if team in team_str:
            teams.add(team)
    
    return teams

def parse_availability_slot(slot_str: str) -> List[str]:
    """Parse time slots like '7 PM - 8 PM, 8 PM - 9 PM' into list of time ranges."""
    if pd.isna(slot_str) or not slot_str:
        return []
    
    # Find all time ranges in format "X PM/AM - Y PM/AM"
    time_pattern = r'(\d{1,2})\s*(AM|PM)\s*-\s*(\d{1,2})\s*(AM|PM)'
    matches = re.findall(time_pattern, slot_str)
    
    time_ranges = []
    for start_hour, start_period, end_hour, end_period in matches:
        # Convert to 24-hour format
        start_24 = convert_to_24h(int(start_hour), start_period)
        end_24 = convert_to_24h(int(end_hour), end_period)
        time_ranges.append(f"{start_24:02d}:00-{end_24:02d}:00")
    
    return time_ranges

def convert_to_24h(hour: int, period: str) -> int:
    """Convert 12-hour format to 24-hour format."""
    if period == 'AM':
        return hour if hour != 12 else 0
    else:  # PM
        return hour if hour == 12 else hour + 12

def parse_ranges(s):
    """Parse availability ranges from format like '2025-09-10 09:00-17:00;2025-09-11 09:00-17:00'"""
    if not s or str(s).strip() == '':
        return []
    spans = []
    for part in str(s).split(';'):
        part = part.strip()
        if not part:
            continue
        date_str, times = part.split(' ')
        start_t, end_t = times.split('-')
        start_dt = dt.datetime.fromisoformat(f'{date_str} {start_t}')
        end_dt = dt.datetime.fromisoformat(f'{date_str} {end_t}')
        spans.append((start_dt, end_dt))
    return spans

def interval_contains(interval, win):
    """Check if interval contains window."""
    (a, b), (x, y) = interval, win
    return a <= x and y <= b

def any_interval_contains(intervals, win):
    """Check if any interval contains the window."""
    return any(interval_contains(iv, win) for iv in intervals)

def load_applicants(path: str) -> List[Dict]:
    """Load and process applicant data."""
    df = pd.read_csv(path)
    applicants = []
    
    for idx, row in df.iterrows():
        email = row['Email Address']
        name = row['First and Last Name']
        
        if pd.isna(email) or pd.isna(name):
            continue
            
        # Create unique ID from email prefix
        app_id = email.split('@')[0] if '@' in email else f"A{idx+1}"
        
        # Parse team preferences  
        teams = parse_team_preferences(row.get('Select the teams are you interested in joining:', ''))
        
        # Parse availability from Wednesday through Sunday
        availability_parts = []
        
        # Map columns to actual dates for weekend blocks
        day_mapping = {
            'Saturday, September 14': '2025-09-14',   # Saturday actual date
            'Sunday, September 15': '2025-09-15'      # Sunday actual date
        }
        
        for day_col, date_str in day_mapping.items():
            if day_col in row:
                time_ranges = parse_availability_slot(row[day_col])
                for time_range in time_ranges:
                    availability_parts.append(f"{date_str} {time_range}")
        
        # Join availability with semicolons
        availability_str = "; ".join(availability_parts) if availability_parts else ""
        
        applicants.append({
            'id': app_id,
            'name': name,
            'availability': availability_str,
            'teams': teams,
            'parsed_availability': parse_ranges(availability_str)
        })
    
    return applicants

def load_recruiters(path: str) -> List[Dict]:
    """Load recruiter data."""
    df = pd.read_csv(path)
    recruiters = []
    
    for _, row in df.iterrows():
        recruiters.append({
            'id': row['recruiter_id'],
            'name': row['recruiter_name'],
            'team': row['team'],
            'availability': row['availability'],
            'parsed_availability': parse_ranges(row['availability'])
        })
    
    return recruiters

def load_blocks(path: str) -> List[Dict]:
    """Load block data and create slot structure."""
    df = pd.read_csv(path)
    blocks = []
    
    for _, row in df.iterrows():
        start_dt = dt.datetime.fromisoformat(f"{row['date']} {row['start']}:00")
        end_dt = dt.datetime.fromisoformat(f"{row['date']} {row['end']}:00")
        
        # Create block structure for precise timing
        block_data = {
            'block_id': row['block_id'],
            'date': row['date'],
            'start': start_dt,
            'end': end_dt,
            'type': row['block_type'],
            'slots': [],
            'groups': []
        }
        
        if row['block_type'] == 'group':
            # Create single group for the 40-minute block
            block_data['groups'].append({
                'group_id': f"{row['block_id']}_G1",
                'slot1': {'start': start_dt, 'end': end_dt},
                'slot2': {'start': start_dt, 'end': end_dt},  # Same time for simplicity
                'priority': 'high'
            })
        
        else:  # individual block
            # Create single slot for the 20-minute block
            block_data['slots'].append({
                'slot_id': row['block_id'],
                'start': start_dt,
                'end': end_dt,
                'hour': 1
            })
        
        blocks.append(block_data)
    
    return blocks

def load_rooms(path: str) -> List[Dict]:
    """Load room data."""
    df = pd.read_csv(path)
    rooms = []
    
    for _, row in df.iterrows():
        rooms.append({
            'room_id': row['room_id'],
            'room_type': row['room_type']
        })
    
    return rooms

def schedule_recruiters(recruiters: List[Dict], blocks: List[Dict], rooms: List[Dict]) -> Dict:
    """Round 1: Schedule recruiters to blocks using OR-Tools."""
    model = cp_model.CpModel()
    
    # Decision variables: recruiter_block_room[r][b][room] = 1 if recruiter r is assigned to block b in room
    recruiter_block_room = {}
    
    for r, recruiter in enumerate(recruiters):
        for b, block in enumerate(blocks):
            for room_idx, room in enumerate(rooms):
                # Only assign recruiters to rooms that match block type
                if (block['type'] == 'group' and room['room_type'] == 'group') or \
                   (block['type'] == 'individual' and room['room_type'] == 'individual'):
                    recruiter_block_room[(r, b, room_idx)] = model.NewBoolVar(f'recruiter_{r}_block_{b}_room_{room_idx}')
    
    # Constraint 1: Each recruiter can only be in one place at a time
    for r, recruiter in enumerate(recruiters):
        for b, block in enumerate(blocks):
            room_assignments = []
            for room_idx, room in enumerate(rooms):
                if (r, b, room_idx) in recruiter_block_room:
                    room_assignments.append(recruiter_block_room[(r, b, room_idx)])
            if room_assignments:
                model.Add(sum(room_assignments) <= 1)
    
    # Constraint 2: For group blocks, ensure one recruiter from each team
    for b, block in enumerate(blocks):
        if block['type'] == 'group':
            for team in TEAMS:
                team_recruiters = []
                for r, recruiter in enumerate(recruiters):
                    if recruiter['team'] == team:
                        for room_idx, room in enumerate(rooms):
                            if room['room_type'] == 'group' and (r, b, room_idx) in recruiter_block_room:
                                team_recruiters.append(recruiter_block_room[(r, b, room_idx)])
                if team_recruiters:
                    model.Add(sum(team_recruiters) >= 1)  # At least one recruiter per team
    
    # Constraint 3: Recruiter availability
    for r, recruiter in enumerate(recruiters):
        for b, block in enumerate(blocks):
            # Check if recruiter is available for this block
            available = any_interval_contains(recruiter['parsed_availability'], (block['start'], block['end']))
            if not available:
                for room_idx, room in enumerate(rooms):
                    if (r, b, room_idx) in recruiter_block_room:
                        model.Add(recruiter_block_room[(r, b, room_idx)] == 0)
    
    # Solve
    solver = cp_model.CpSolver()
    status = solver.Solve(model)
    
    # Extract solution
    recruiter_assignments = {}
    if status == cp_model.OPTIMAL or status == cp_model.FEASIBLE:
        for r, recruiter in enumerate(recruiters):
            for b, block in enumerate(blocks):
                for room_idx, room in enumerate(rooms):
                    if (r, b, room_idx) in recruiter_block_room and solver.Value(recruiter_block_room[(r, b, room_idx)]) == 1:
                        if block['block_id'] not in recruiter_assignments:
                            recruiter_assignments[block['block_id']] = []
                        recruiter_assignments[block['block_id']].append({
                            'recruiter': recruiter,
                            'room': room,
                            'block': block
                        })
    
    return recruiter_assignments

def schedule_applicants(applicants: List[Dict], recruiter_assignments: Dict, blocks: List[Dict]) -> Tuple[Dict, List[str]]:
    """Round 2: Schedule applicants to slots/groups using OR-Tools."""
    model = cp_model.CpModel()
    
    # Decision variables for individual slots and groups
    applicant_slot = {}
    applicant_group = {}
    
    # Create variables for individual slots
    for a, applicant in enumerate(applicants):
        for b, block in enumerate(blocks):
            if block['type'] == 'individual':
                for slot in block['slots']:
                    applicant_slot[(a, block['block_id'], slot['slot_id'])] = model.NewBoolVar(f'app_{a}_slot_{slot["slot_id"]}')
            else:  # group block
                for group in block['groups']:
                    applicant_group[(a, block['block_id'], group['group_id'])] = model.NewBoolVar(f'app_{a}_group_{group["group_id"]}')
    
    # Constraint 1: Each applicant assigned to at most one individual slot and one group
    for a, applicant in enumerate(applicants):
        # At most one individual slot
        individual_assignments = []
        for b, block in enumerate(blocks):
            if block['type'] == 'individual':
                for slot in block['slots']:
                    if (a, block['block_id'], slot['slot_id']) in applicant_slot:
                        individual_assignments.append(applicant_slot[(a, block['block_id'], slot['slot_id'])])
        if individual_assignments:
            model.Add(sum(individual_assignments) <= 1)
        
        # At most one group
        group_assignments = []
        for b, block in enumerate(blocks):
            if block['type'] == 'group':
                for group in block['groups']:
                    if (a, block['block_id'], group['group_id']) in applicant_group:
                        group_assignments.append(applicant_group[(a, block['block_id'], group['group_id'])])
        if group_assignments:
            model.Add(sum(group_assignments) <= 1)
    
    # Constraint 2: No time overlap between individual and group assignments
    for a, applicant in enumerate(applicants):
        for b1, block1 in enumerate(blocks):
            if block1['type'] == 'individual':
                for slot in block1['slots']:
                    if (a, block1['block_id'], slot['slot_id']) in applicant_slot:
                        # Check against all group assignments for time conflicts
                        for b2, block2 in enumerate(blocks):
                            if block2['type'] == 'group':
                                for group in block2['groups']:
                                    if (a, block2['block_id'], group['group_id']) in applicant_group:
                                        # Check if times overlap
                                        slot_start, slot_end = slot['start'], slot['end']
                                        group_start1 = group['slot1']['start']
                                        group_end1 = group['slot1']['end']
                                        group_start2 = group['slot2']['start']
                                        group_end2 = group['slot2']['end']
                                        
                                        if (slot_start < group_end1 and slot_end > group_start1) or \
                                           (slot_start < group_end2 and slot_end > group_start2):
                                            # Time conflict - can't assign both
                                            model.Add(applicant_slot[(a, block1['block_id'], slot['slot_id'])] + 
                                                    applicant_group[(a, block2['block_id'], group['group_id'])] <= 1)
    
    # Constraint 3: Applicant availability
    for a, applicant in enumerate(applicants):
        for b, block in enumerate(blocks):
            if block['type'] == 'individual':
                for slot in block['slots']:
                    if (a, block['block_id'], slot['slot_id']) in applicant_slot:
                        available = any_interval_contains(applicant['parsed_availability'], (slot['start'], slot['end']))
                        if not available:
                            model.Add(applicant_slot[(a, block['block_id'], slot['slot_id'])] == 0)
            else:  # group
                for group in block['groups']:
                    if (a, block['block_id'], group['group_id']) in applicant_group:
                        # Must be available for both slots in the group
                        available1 = any_interval_contains(applicant['parsed_availability'], 
                                                         (group['slot1']['start'], group['slot1']['end']))
                        available2 = any_interval_contains(applicant['parsed_availability'], 
                                                         (group['slot2']['start'], group['slot2']['end']))
                        if not (available1 and available2):
                            model.Add(applicant_group[(a, block['block_id'], group['group_id'])] == 0)
    
    # Constraint 4: Team matching - applicants can only be assigned to blocks with recruiters from their teams
    for a, applicant in enumerate(applicants):
        if not applicant['teams']:  # Skip if no team preferences
            continue
            
        for b, block in enumerate(blocks):
            block_id = block['block_id']
            if block_id in recruiter_assignments:
                # Get teams of recruiters assigned to this block
                recruiter_teams = {assignment['recruiter']['team'] for assignment in recruiter_assignments[block_id]}
                
                # Check if applicant has any matching team
                has_matching_team = bool(applicant['teams'].intersection(recruiter_teams))
                
                if not has_matching_team:
                    # Can't assign this applicant to this block
                    if block['type'] == 'individual':
                        for slot in block['slots']:
                            if (a, block_id, slot['slot_id']) in applicant_slot:
                                model.Add(applicant_slot[(a, block_id, slot['slot_id'])] == 0)
                    else:  # group
                        for group in block['groups']:
                            if (a, block_id, group['group_id']) in applicant_group:
                                model.Add(applicant_group[(a, block_id, group['group_id'])] == 0)
    
    # Objective: Maximize number of applicants scheduled
    objective_terms = []
    for a, applicant in enumerate(applicants):
        for b, block in enumerate(blocks):
            if block['type'] == 'individual':
                for slot in block['slots']:
                    if (a, block['block_id'], slot['slot_id']) in applicant_slot:
                        objective_terms.append(applicant_slot[(a, block['block_id'], slot['slot_id'])])
            else:  # group
                for group in block['groups']:
                    if (a, block['block_id'], group['group_id']) in applicant_group:
                        # Prioritize high-priority groups (G1, G3)
                        weight = 2 if group['priority'] == 'high' else 1
                        objective_terms.append(weight * applicant_group[(a, block['block_id'], group['group_id'])])
    
    model.Maximize(sum(objective_terms))
    
    # Solve
    solver = cp_model.CpSolver()
    status = solver.Solve(model)
    
    # Extract solution
    applicant_assignments = {}
    unscheduled = []
    
    if status == cp_model.OPTIMAL or status == cp_model.FEASIBLE:
        scheduled_applicants = set()
        
        # Extract individual slot assignments
        for a, applicant in enumerate(applicants):
            for b, block in enumerate(blocks):
                if block['type'] == 'individual':
                    for slot in block['slots']:
                        if (a, block['block_id'], slot['slot_id']) in applicant_slot and \
                           solver.Value(applicant_slot[(a, block['block_id'], slot['slot_id'])]) == 1:
                            applicant_assignments[applicant['id']] = {
                                'type': 'individual',
                                'block_id': block['block_id'],
                                'slot_id': slot['slot_id'],
                                'slot': slot
                            }
                            scheduled_applicants.add(applicant['id'])
        
        # Extract group assignments
        for a, applicant in enumerate(applicants):
            for b, block in enumerate(blocks):
                if block['type'] == 'group':
                    for group in block['groups']:
                        if (a, block['block_id'], group['group_id']) in applicant_group and \
                           solver.Value(applicant_group[(a, block['block_id'], group['group_id'])]) == 1:
                            if applicant['id'] not in applicant_assignments:
                                applicant_assignments[applicant['id']] = {}
                            applicant_assignments[applicant['id']].update({
                                'group_type': 'group',
                                'group_block_id': block['block_id'],
                                'group_id': group['group_id'],
                                'group': group
                            })
                            scheduled_applicants.add(applicant['id'])
        
        # Find unscheduled applicants
        for applicant in applicants:
            if applicant['id'] not in scheduled_applicants:
                unscheduled.append(applicant['id'])
    
    return applicant_assignments, unscheduled

def write_output_files(recruiter_assignments: Dict, applicant_assignments: Dict, unscheduled: List[str], 
                      applicants: List[Dict], recruiters: List[Dict], blocks: List[Dict], output_dir: str = "results"):
    """Write output CSV files to organized directory structure."""
    
    # Create timestamped output directory
    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    run_dir = Path(output_dir) / f"run_{timestamp}"
    run_dir.mkdir(parents=True, exist_ok=True)
    
    # Create subdirectories for better organization
    schedules_dir = run_dir / "schedules"
    summaries_dir = run_dir / "summaries"
    schedules_dir.mkdir(exist_ok=True)
    summaries_dir.mkdir(exist_ok=True)
    
    # File paths with organized structure
    recruiter_file = schedules_dir / "recruiters_schedule.csv"
    applicant_file = schedules_dir / "applicants_schedule.csv"
    unscheduled_file = schedules_dir / "unscheduled_applicants.csv"
    summary_file = summaries_dir / "run_summary.txt"
    
    # 1. Recruiter schedule
    recruiter_rows = []
    for block_id, assignments in recruiter_assignments.items():
        block = next(b for b in blocks if b['block_id'] == block_id)
        for assignment in assignments:
            recruiter_rows.append({
                'block_id': block_id,
                'recruiter_id': assignment['recruiter']['id'],
                'recruiter_name': assignment['recruiter']['name'],
                'team': assignment['recruiter']['team'],
                'room_id': assignment['room']['room_id'],
                'start': block['start'].strftime('%Y-%m-%d %H:%M:%S'),
                'end': block['end'].strftime('%Y-%m-%d %H:%M:%S')
            })
    
    with open(recruiter_file, 'w', newline='') as f:
        if recruiter_rows:
            writer = csv.DictWriter(f, fieldnames=recruiter_rows[0].keys())
            writer.writeheader()
            writer.writerows(recruiter_rows)
    
    # 2. Applicant schedule
    applicant_rows = []
    for app_id, assignment in applicant_assignments.items():
        applicant = next(a for a in applicants if a['id'] == app_id)
        row = {
            'applicant_id': app_id,
            'applicant_name': applicant['name'],
            'teams': ','.join(applicant['teams']) if applicant['teams'] else 'None'
        }
        
        # Individual slot info
        if 'type' in assignment and assignment['type'] == 'individual':
            row.update({
                'individual_block_id': assignment['block_id'],
                'individual_slot_id': assignment['slot_id'],
                'individual_start': assignment['slot']['start'].strftime('%Y-%m-%d %H:%M:%S'),
                'individual_end': assignment['slot']['end'].strftime('%Y-%m-%d %H:%M:%S')
            })
        else:
            row.update({
                'individual_block_id': '',
                'individual_slot_id': '',
                'individual_start': '',
                'individual_end': ''
            })
        
        # Group info
        if 'group_type' in assignment:
            row.update({
                'group_block_id': assignment['group_block_id'],
                'group_id': assignment['group_id'],
                'group_slot1_start': assignment['group']['slot1']['start'].strftime('%Y-%m-%d %H:%M:%S'),
                'group_slot1_end': assignment['group']['slot1']['end'].strftime('%Y-%m-%d %H:%M:%S'),
                'group_slot2_start': assignment['group']['slot2']['start'].strftime('%Y-%m-%d %H:%M:%S'),
                'group_slot2_end': assignment['group']['slot2']['end'].strftime('%Y-%m-%d %H:%M:%S')
            })
        else:
            row.update({
                'group_block_id': '',
                'group_id': '',
                'group_slot1_start': '',
                'group_slot1_end': '',
                'group_slot2_start': '',
                'group_slot2_end': ''
            })
        
        applicant_rows.append(row)
    
    with open(applicant_file, 'w', newline='') as f:
        if applicant_rows:
            writer = csv.DictWriter(f, fieldnames=applicant_rows[0].keys())
            writer.writeheader()
            writer.writerows(applicant_rows)
    
    # 3. Unscheduled applicants
    with open(unscheduled_file, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['applicant_id'])
        for app_id in unscheduled:
            writer.writerow([app_id])
    
    # 4. Generate run summary
    saturday_count = sum(1 for assignment in applicant_assignments.values() 
                        if 'block_id' in assignment and assignment['block_id'].startswith('S14'))
    sunday_count = sum(1 for assignment in applicant_assignments.values() 
                      if 'block_id' in assignment and assignment['block_id'].startswith('U15'))
    
    with open(summary_file, 'w') as f:
        f.write(f"SCHEDULING RUN SUMMARY\n")
        f.write(f"=====================\n")
        f.write(f"Run Date: {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Output Directory: {run_dir}\n\n")
        f.write(f"RESULTS:\n")
        f.write(f"Total Applicants: {len(applicants)}\n")
        f.write(f"Successfully Scheduled: {len(applicant_assignments)} ({100*len(applicant_assignments)/len(applicants):.1f}%)\n")
        f.write(f"Unscheduled: {len(unscheduled)} ({100*len(unscheduled)/len(applicants):.1f}%)\n\n")
        f.write(f"DAY DISTRIBUTION:\n")
        f.write(f"Saturday Appointments: {saturday_count}\n")
        f.write(f"Sunday Appointments: {sunday_count}\n\n")
        f.write(f"OUTPUT FILES:\n")
        f.write(f"- schedules/recruiters_schedule.csv\n")
        f.write(f"- schedules/applicants_schedule.csv\n")
        f.write(f"- schedules/unscheduled_applicants.csv\n")
        f.write(f"- summaries/run_summary.txt\n")
    
    print(f"Output files written to: {run_dir}")
    print(f"  - schedules/recruiters_schedule.csv")
    print(f"  - schedules/applicants_schedule.csv") 
    print(f"  - schedules/unscheduled_applicants.csv")
    print(f"  - summaries/run_summary.txt")
    
    return str(run_dir)

def main():
    parser = argparse.ArgumentParser(description='Autoscheduler for interview blocks')
    parser.add_argument('--input-dir', default='.', help='Input directory containing CSV files')
    parser.add_argument('--output-dir', default='results', help='Output directory for results')
    
    args = parser.parse_args()
    
    # Load input files
    print("Loading input files...")
    applicants = load_applicants(os.path.join(args.input_dir, 'applicant_info.csv'))
    recruiters = load_recruiters(os.path.join(args.input_dir, 'recruiters.csv'))
    blocks = load_blocks(os.path.join(args.input_dir, 'blocks.csv'))
    rooms = load_rooms(os.path.join(args.input_dir, 'rooms.csv'))
    
    print(f"Loaded {len(applicants)} applicants, {len(recruiters)} recruiters, {len(blocks)} blocks, {len(rooms)} rooms")
    
    # Round 1: Schedule recruiters
    print("\nRound 1: Scheduling recruiters to blocks...")
    recruiter_assignments = schedule_recruiters(recruiters, blocks, rooms)
    print(f"Scheduled recruiters to {len(recruiter_assignments)} blocks")
    
    # Round 2: Schedule applicants
    print("\nRound 2: Scheduling applicants to slots/groups...")
    applicant_assignments, unscheduled = schedule_applicants(applicants, recruiter_assignments, blocks)
    print(f"Scheduled {len(applicant_assignments)} applicants, {len(unscheduled)} unscheduled")
    
    # Write output files
    print("\nWriting output files...")
    output_dir = write_output_files(recruiter_assignments, applicant_assignments, unscheduled, 
                                  applicants, recruiters, blocks, args.output_dir)
    
    print(f"\nScheduling complete!")
    print(f"Success rate: {len(applicant_assignments)}/{len(applicants)} ({100*len(applicant_assignments)/len(applicants):.1f}%)")
    print(f"Results saved to: {output_dir}")

if __name__ == "__main__":
    main()
