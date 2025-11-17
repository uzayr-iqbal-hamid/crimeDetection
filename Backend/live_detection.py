import cv2
import numpy as np
import asyncio
from typing import Optional, Dict, Any, List
from datetime import datetime
import logging
from ml_model import get_crime_model, CrimeDetectionModel
from database import SessionLocal, Detection, Alert
from websocket_manager import websocket_manager
import base64
import colorama
from colorama import Fore, Back, Style

# Initialize colorama
colorama.init(autoreset=True)

logger = logging.getLogger(__name__)

class LiveDetectionManager:
    def __init__(self):
        self.model: CrimeDetectionModel = get_crime_model()
        self.active_tasks: Dict[int, asyncio.Task] = {}
        self.active_feeds: Dict[int, Any] = {}
        self.active_streams: Dict[int, bool] = {}
        self.latest_frames: Dict[int, bytes] = {}
        self.detection_history: Dict[int, List] = {}  # Track recent detections
        self.frame_skip_count: Dict[int, int] = {}  # Skip frames to reduce processing

    async def start_camera_detection(self, camera_id: int, source: any = 0) -> bool:
        print(f"\n{Fore.YELLOW}{'='*60}")
        print(f"{Fore.YELLOW}[STARTING] Camera detection for Camera {camera_id}")
        print(f"{Fore.CYAN}Source: {source} (type: {type(source)})")
        
        # Only stop if there's an existing detection
        if camera_id in self.active_tasks:
            print(f"{Fore.YELLOW}Stopping existing detection for Camera {camera_id}")
            await self.stop_camera_detection(camera_id)

        try:
            if isinstance(source, str) and source.isdigit():
                source = int(source)
                print(f"{Fore.GREEN}Converted source to int: {source}")

            print(f"{Fore.BLUE}Attempting to open camera with source: {source}")
            cap = cv2.VideoCapture(source)
            if not cap.isOpened():
                print(f"{Fore.RED}FAILED: Could not open camera source: {source}")
                logger.error(f"Failed to open camera source: {source}")
                return False
            
            print(f"{Fore.GREEN}Camera opened successfully!")
            
            # Test if we can read a frame
            print(f"{Fore.BLUE}Testing frame read...")
            test_ret, test_frame = cap.read()
            if not test_ret:
                print(f"{Fore.RED}FAILED: Camera opened but cannot read frames")
                logger.error(f"Camera opened but cannot read frames from source: {source}")
                cap.release()
                return False
            
            print(f"{Fore.GREEN}Frame read successful! Frame shape: {test_frame.shape if test_frame is not None else 'None'}")
            print(f"{Fore.CYAN}{'='*60}\n")
            
            logger.info(f"Camera successfully opened for source: {source}, frame size: {test_frame.shape if test_frame is not None else 'None'}")

            self.active_feeds[camera_id] = cap
            self.active_streams[camera_id] = True
            self.detection_history[camera_id] = []
            self.frame_skip_count[camera_id] = 0
            
            # Create a wrapper function to handle task errors
            async def detection_task_wrapper():
                try:
                    print(f"{Fore.GREEN}[TASK] Starting detection loop for Camera {camera_id}")
                    # Verify camera is still working before starting loop
                    if not cap.isOpened():
                        print(f"{Fore.RED}[ERROR] Camera not open when starting detection loop")
                        # Clean up
                        if camera_id in self.active_streams:
                            self.active_streams.pop(camera_id)
                        if camera_id in self.active_feeds:
                            self.active_feeds.pop(camera_id)
                        if camera_id in self.active_tasks:
                            self.active_tasks.pop(camera_id)
                        return
                    
                    # Test one more frame read
                    test_ret, test_frame = await asyncio.to_thread(cap.read)
                    if not test_ret:
                        print(f"{Fore.RED}[ERROR] Cannot read frame before starting detection loop")
                        # Clean up
                        cap.release()
                        if camera_id in self.active_streams:
                            self.active_streams.pop(camera_id)
                        if camera_id in self.active_feeds:
                            self.active_feeds.pop(camera_id)
                        if camera_id in self.active_tasks:
                            self.active_tasks.pop(camera_id)
                        return
                    
                    print(f"{Fore.GREEN}[OK] Camera verified, starting detection loop")
                    await self._detection_loop(camera_id, cap)
                except asyncio.CancelledError:
                    print(f"{Fore.YELLOW}[TASK] Detection task for Camera {camera_id} cancelled")
                    raise
                except Exception as e:
                    print(f"{Fore.RED}[ERROR] Detection task failed for Camera {camera_id}: {e}")
                    logger.error(f"Detection task failed for camera {camera_id}: {e}")
                    await self.stop_camera_detection(camera_id)
            
            # Create and start the task
            print(f"{Fore.BLUE}[TASK] Creating detection task for Camera {camera_id}")
            task = asyncio.create_task(detection_task_wrapper())
            self.active_tasks[camera_id] = task
            
            print(f"{Fore.GREEN}[SUCCESS] Camera detection started for Camera {camera_id}")
            print(f"{Fore.CYAN}Active cameras: {list(self.active_tasks.keys())}")
            print(f"{Fore.CYAN}{'='*60}\n")
            logger.info(f"Started live detection for camera {camera_id}")
            return True

        except Exception as e:
            logger.error(f"Error starting camera detection: {e}")
            return False

    async def stop_camera_detection(self, camera_id: int) -> bool:
        if camera_id in self.active_tasks:
            task = self.active_tasks.pop(camera_id)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                logger.info(f"Detection task for camera {camera_id} cancelled.")

        if camera_id in self.active_feeds:
            cap = self.active_feeds.pop(camera_id)
            await asyncio.to_thread(cap.release)
            logger.info(f"Camera {camera_id} released.")
        
        if camera_id in self.active_streams:
            self.active_streams.pop(camera_id)
        
        if camera_id in self.latest_frames:
            self.latest_frames.pop(camera_id)
        
        if camera_id in self.detection_history:
            self.detection_history.pop(camera_id)
        
        if camera_id in self.frame_skip_count:
            self.frame_skip_count.pop(camera_id)
        
        return True

    async def _detection_loop(self, camera_id: int, cap: cv2.VideoCapture):
        detection_interval = 0.5  # Process frames twice per second
        frame_skip = 5  # Process every 5th frame for detection
        consecutive_detections_required = 3  # Need 3 consecutive detections to trigger alert
        consecutive_failures = 0
        max_failures = 10
        source = None  # Store source for reconnection
        
        # Get the source for potential reconnection
        if camera_id in self.active_feeds:
            # Try to get the source from the camera properties
            try:
                backend_api = int(cap.get(cv2.CAP_PROP_BACKEND))
                if backend_api == cv2.CAP_DSHOW:
                    source = cap.get(cv2.CAP_PROP_DEVICE_ID)
                else:
                    source = 1  # Default to webcam index 1
            except:
                source = 1
        
        while True:
            try:
                ret, frame = await asyncio.to_thread(cap.read)
                if not ret:
                    consecutive_failures += 1
                    print(f"{Fore.YELLOW}[FRAME] Failed to read frame from camera {camera_id} (failure {consecutive_failures}/{max_failures})")
                    logger.warning(f"Failed to read frame from camera {camera_id} (failure {consecutive_failures}/{max_failures})")
                    if consecutive_failures >= max_failures:
                        print(f"{Fore.RED}[CAMERA] Camera {camera_id} appears to be disconnected, attempting reconnection...")
                        logger.error(f"Camera {camera_id} appears to be disconnected, attempting reconnection...")
                        # Try to reconnect
                        if source is not None:
                            cap.release()
                            await asyncio.sleep(2.0)
                            new_cap = cv2.VideoCapture(source)
                            if new_cap.isOpened():
                                self.active_feeds[camera_id] = new_cap
                                cap = new_cap
                                consecutive_failures = 0
                                print(f"{Fore.GREEN}[CAMERA] Successfully reconnected camera {camera_id}")
                                logger.info(f"Successfully reconnected camera {camera_id}")
                                continue
                            else:
                                print(f"{Fore.RED}[CAMERA] Failed to reconnect camera {camera_id}")
                                logger.error(f"Failed to reconnect camera {camera_id}")
                                new_cap.release()
                                break
                        else:
                            break
                    await asyncio.sleep(0.1)
                    continue
                
                # Reset failure counter on successful frame read
                consecutive_failures = 0
                frame_count += 1
                
                # Log frame reading every 10 frames
                if frame_count % 10 == 0:
                    print(f"{Fore.GREEN}[FRAME] Successfully read frame {frame_count} from camera {camera_id}")
                
                # Store latest frame for MJPEG stream
                _, buffer = cv2.imencode('.jpg', frame)
                self.latest_frames[camera_id] = buffer.tobytes()
                
                # Frame skipping logic
                self.frame_skip_count[camera_id] += 1
                if self.frame_skip_count[camera_id] < frame_skip:
                    await asyncio.sleep(0.1)
                    continue
                self.frame_skip_count[camera_id] = 0
                
                # Process frame for detection
                await self._process_frame_with_history(camera_id, frame, consecutive_detections_required)
                await asyncio.sleep(detection_interval)

            except asyncio.CancelledError:
                logger.info(f"Detection loop for camera {camera_id} cancelled.")
                break
            except cv2.error as e:
                logger.error(f"OpenCV error in detection loop for camera {camera_id}: {e}")
                consecutive_failures += 1
                if consecutive_failures >= max_failures:
                    logger.error(f"Too many OpenCV errors for camera {camera_id}, stopping detection")
                    break
                await asyncio.sleep(2.0)
                continue
            except Exception as e:
                logger.error(f"Unexpected error in detection loop for camera {camera_id}: {e}")
                consecutive_failures += 1
                if consecutive_failures >= max_failures:
                    logger.error(f"Too many errors for camera {camera_id}, stopping detection")
                    break
                await asyncio.sleep(1.0)
                continue

    async def _process_frame_with_history(self, camera_id: int, frame: np.ndarray, consecutive_required: int):
        """Process frame with history tracking to reduce false positives."""
        try:
            logger.info(f"Processing frame for camera {camera_id}, frame shape: {frame.shape}")
            prediction = await asyncio.to_thread(self.model.predict_frame, frame)
            logger.info(f"Raw prediction received for camera {camera_id}: {prediction}")
            
            # Validate prediction
            if not prediction or not isinstance(prediction, dict):
                logger.warning(f"Invalid prediction from model for camera {camera_id}: {prediction}")
                return
            
            # Check if any crime has higher confidence than NormalVideos
            all_predictions = prediction.get('all_predictions', {})
            normal_confidence = all_predictions.get('NormalVideos', 0)
            
            # Sort predictions by confidence
            sorted_predictions = sorted(all_predictions.items(), key=lambda x: x[1], reverse=True)
            
            # Get top 3 predictions
            top_3 = sorted_predictions[:3]
            
            # Print colored top 3 predictions
            print(f"\n{Fore.CYAN}{'='*60}")
            print(f"{Fore.YELLOW}[CAMERA {camera_id}] TOP 3 PREDICTIONS:")
            for i, (pred_type, confidence) in enumerate(top_3, 1):
                if pred_type == 'NormalVideos':
                    color = Fore.GREEN
                elif confidence > 0.112:
                    color = Fore.RED
                elif confidence > 0.110:
                    color = Fore.YELLOW
                else:
                    color = Fore.WHITE
                print(f"  {i}. {color}{pred_type:<15} {Fore.BLUE}{confidence:.3f}")
            print(f"{Fore.CYAN}{'='*60}\n")
            
            # Check if the top prediction is a crime (not NormalVideos)
            top_prediction = top_3[0] if top_3 else None
            if top_prediction and top_prediction[0] != 'NormalVideos' and top_prediction[1] > normal_confidence:
                max_crime_type = top_prediction[0]
                max_crime_confidence = top_prediction[1]
            else:
                max_crime_type = None
                max_crime_confidence = 0
            
            # Only proceed if a crime has higher confidence than NormalVideos
            if max_crime_type is None:
                logger.info(f"No crime higher than NormalVideos ({normal_confidence:.3f}) for camera {camera_id}")
                return
            
            # Update prediction with the highest crime
            prediction['crime_type'] = max_crime_type
            prediction['confidence'] = max_crime_confidence
            prediction['is_crime'] = True
            prediction['severity'] = 'medium'  # Default severity
            
            logger.info(f"Crime {max_crime_type} ({max_crime_confidence:.3f}) > NormalVideos ({normal_confidence:.3f}) for camera {camera_id}")
            # Print colored crime alert
            print(f"\n{Back.RED}{Fore.WHITE}⚠ CRIME DETECTED! ⚠{Style.reset_all}")
            print(f"{Fore.RED}[ALERT] Camera {camera_id}: {max_crime_type} (Confidence: {max_crime_confidence:.3f})")
            print(f"{Fore.GREEN}NormalVideos confidence: {normal_confidence:.3f}")
            print(f"{Back.RED}{Fore.WHITE}{'='*60}{Style.reset_all}\n")
            
            # Add to detection history
            self.detection_history[camera_id].append(prediction)
            logger.info(f"Added prediction to history for camera {camera_id}, history length: {len(self.detection_history[camera_id])}")
            
            # Keep only last 10 detections
            if len(self.detection_history[camera_id]) > 10:
                self.detection_history[camera_id] = self.detection_history[camera_id][-10:]
            
            # Check if we have enough consecutive detections
            if len(self.detection_history[camera_id]) >= consecutive_required:
                recent_detections = self.detection_history[camera_id][-consecutive_required:]
                logger.info(f"Checking {len(recent_detections)} recent detections for camera {camera_id}")
                
                # Check if all recent detections are crimes
                if all(d.get('is_crime', False) for d in recent_detections):
                    crime_types = [d.get('crime_type') for d in recent_detections]
                    if len(set(crime_types)) == 1:  # All same crime type
                        avg_confidence = sum(d.get('confidence', 0) for d in recent_detections) / len(recent_detections)
                        logger.info(f"Consecutive crime detections: {crime_types[0]}, avg confidence: {avg_confidence}")
                        
                        # Lower threshold since we already beat NormalVideos
                        if avg_confidence >= 0.1:  # Much lower threshold now
                            logger.info(f"Crime detected: {crime_types[0]} on Camera {camera_id}")
                            
                            # Use the latest frame for saving
                            latest_prediction = recent_detections[-1]
                            detection_id = await self._save_detection(camera_id, latest_prediction, frame)
                            
                            if latest_prediction['severity'] in ['high', 'critical']:
                                await self._create_alert(detection_id, latest_prediction)
                            await self._send_realtime_update(camera_id, latest_prediction, detection_id)
                            
                            # Clear history after successful detection
                            self.detection_history[camera_id] = []
                        else:
                            logger.info(f"Confidence too low: {avg_confidence} < 0.1")
                    else:
                        logger.info(f"Crime types not consistent: {crime_types}")
                else:
                    logger.info(f"Not all detections are crimes, checking recent: {[d.get('is_crime', False) for d in recent_detections]}")

        except Exception as e:
            logger.error(f"Error processing frame with history for camera {camera_id}: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            # Don't re-raise, just log and continue

    async def _process_frame(self, camera_id: int, frame: np.ndarray):
        try:
            prediction = await asyncio.to_thread(self.model.predict_frame, frame)
            logger.info(f"Camera {camera_id} prediction: {prediction}")
            
            if prediction and prediction['is_crime']:
                logger.info(f"Crime detected! Camera {camera_id}, Type: {prediction.get('crime_type')}, Confidence: {prediction.get('confidence')}")
                detection_id = await self._save_detection(camera_id, prediction, frame)
                if prediction['severity'] in ['high', 'critical']:
                    await self._create_alert(detection_id, prediction)
                await self._send_realtime_update(camera_id, prediction, detection_id)

        except Exception as e:
            logger.error(f"Error processing frame: {e}")

    async def _save_detection(self, camera_id: int, prediction: Dict, frame: np.ndarray) -> int:
        try:
            with SessionLocal() as db:
                _, buffer = cv2.imencode('.jpg', frame)
                image_path = f"uploads/detection_{datetime.utcnow().timestamp()}.jpg"
                with open(image_path, "wb") as f:
                    f.write(buffer)

                detection = Detection(
                    camera_id=camera_id,
                    detection_type=prediction['crime_type'],
                    confidence=prediction['confidence'],
                    severity=prediction['severity'],
                    timestamp=datetime.utcnow(),
                    image_path=image_path
                )
                db.add(detection)
                db.commit()
                return detection.id
        except Exception as e:
            logger.error(f"Error saving detection: {e}")
            return 0

    async def _create_alert(self, detection_id: int, prediction: Dict):
        try:
            with SessionLocal() as db:
                alert = Alert(
                    detection_id=detection_id,
                    severity=prediction['severity'],
                    message=f"Crime detected: {prediction['crime_type']}"
                )
                db.add(alert)
                db.commit()
        except Exception as e:
            logger.error(f"Error creating alert: {e}")

    async def _send_realtime_update(self, camera_id: int, prediction: Dict, detection_id: int):
        message = {
            "type": "live_detection",
            "camera_id": camera_id,
            "detection_id": detection_id,
            **prediction
        }
        await websocket_manager.broadcast(message)

    async def process_uploaded_file(self, file_path: str, camera_id: int) -> Dict[str, Any]:
        file_ext = file_path.lower().split('.')[-1]
        if file_ext in ['jpg', 'jpeg', 'png']:
            return await self._process_image(file_path, camera_id)
        elif file_ext in ['mp4', 'avi', 'mov']:
            return await self._process_video(file_path, camera_id)
        else:
            return {"error": "Unsupported file format"}

    async def _process_image(self, image_path: str, camera_id: int) -> Dict[str, Any]:
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            return {"error": "Failed to load image"}
        
        prediction = await asyncio.to_thread(self.model.predict_frame, image)
        if prediction and prediction['is_crime']:
            await self._save_detection(camera_id, prediction, image)
        return prediction

    async def _process_video(self, video_path: str, camera_id: int) -> Dict[str, Any]:
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return {"error": "Failed to open video"}

        detections = []
        frame_count = 0
        fps = cap.get(cv2.CAP_PROP_FPS)

        while True:
            ret, frame = await asyncio.to_thread(cap.read)
            if not ret:
                break
            
            frame_count += 1
            if frame_count % int(fps) == 0:  # Process one frame per second
                prediction = await asyncio.to_thread(self.model.predict_frame, frame)
                if prediction and prediction['is_crime']:
                    detection_id = await self._save_detection(camera_id, prediction, frame)
                    detections.append({
                        "detection_id": detection_id,
                        "timestamp": frame_count / fps,
                        **prediction
                    })
        
        cap.release()
        return {"detections": detections, "message": f"Video processed. Found {len(detections)} detections."}

    def get_camera_frame(self, camera_id: int) -> Optional[bytes]:
        # Return the latest frame from the buffer
        if camera_id in self.latest_frames:
            return self.latest_frames[camera_id]
        return None

    async def get_active_cameras(self) -> List[int]:
        return list(self.active_tasks.keys())

    async def cleanup(self):
        await asyncio.gather(*[self.stop_camera_detection(cam_id) for cam_id in list(self.active_tasks.keys())])

# Global instance
live_detection_manager = LiveDetectionManager()

